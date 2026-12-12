"""Manage cookies for platform requests."""

from __future__ import annotations

import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from http import cookiejar
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlparse

import logging

logger = logging.getLogger("plugin.multi_platform_parser.v2")

from ..config import ParserItem, PluginConfig


@dataclass(slots=True)
class Cookie:
    """Store a cookie and the scope in which it can be sent.

    Attributes:
        domain: Exact host, or a domain with a leading dot to include subdomains.
        path: Request path prefix.
        name: Cookie name.
        value: Cookie value.
        secure: Whether the cookie requires HTTPS.
        expires: Unix timestamp in seconds, with zero for a session cookie.
    """

    domain: str
    path: str
    name: str
    value: str = field(repr=False)
    secure: bool
    expires: int

    def __post_init__(self) -> None:
        self.domain = self.domain.lower()

    def is_expired(self) -> bool:
        """Check the expiration against the current time.

        Returns:
            Whether the cookie's expiration time has passed or been reached.
        """
        return self.expires != 0 and self.expires <= int(time.time())

    def match(self, domain: str, path: str, secure: bool) -> bool:
        """Check whether this unexpired cookie can be sent with a request.

        Args:
            domain: Lowercase host name of the request.
            path: Request path, excluding the query string.
            secure: Whether the request uses HTTPS.

        Returns:
            Whether the cookie matches the request.
        """
        if self.is_expired():
            return False

        if self.secure and not secure:
            return False

        if not self._domain_matches(domain):
            return False

        return self._path_matches(path)

    def _domain_matches(self, request_domain: str) -> bool:
        cookie_domain = self.domain

        if cookie_domain.startswith("."):
            suffix = cookie_domain[1:]
            return request_domain == suffix or request_domain.endswith(f".{suffix}")

        return request_domain == cookie_domain

    def _path_matches(self, request_path: str) -> bool:
        if request_path == self.path:
            return True
        if not request_path.startswith(self.path):
            return False
        if self.path.endswith("/"):
            return True
        return (
            len(request_path) > len(self.path) and request_path[len(self.path)] == "/"
        )


class CookieJar:
    """Load a parser's configured cookies for HTTP requests and downloaders.

    Access to cookies reloads the jar when the platform's configuration changes.
    Reloading resets in-memory response cookies and removes the generated file.

    Attributes:
        domain: Default domain used for manual Cookie headers and lookups.
    """

    def __init__(
        self, config: PluginConfig, parser_cfg: ParserItem, domain: str
    ) -> None:
        """Load the Cookie header or Netscape text configured for a parser.

        Args:
            config: Plugin configuration supplying cookie text and the file directory.
            parser_cfg: Parser configuration identifying the platform.
            domain: Default host name for manual Cookie headers and lookups.

        Raises:
            OSError: A previously generated cookie file could not be removed.
        """
        self.domain = domain.lower()

        self._config = config
        self._platform = parser_cfg.name
        self._cookie_file = config.cookie_dir / f"{self._platform}_cookies.txt"
        self._cookies: list[Cookie] = []
        self._raw_cookies: str | None = None
        self._sync_config()

    def _sync_config(self) -> None:
        raw = self._config.get_cookies(self._platform)
        if not raw:
            # 扫码登录成功后保存的 Cookie，配置留空时作为回退
            raw = self._read_saved_cookie_file()
        if raw == self._raw_cookies:
            return
        self._cookies.clear()
        self._load_from_cookies_str(raw)
        self._raw_cookies = raw
        # The downloader file is derived from the current configuration.
        self._cookie_file.unlink(missing_ok=True)

    def _read_saved_cookie_file(self) -> str:
        """读取扫码登录保存的 Cookie 文本，不存在时返回空串。"""
        path = self._config.cookie_dir / f"{self._platform}_saved_cookies.txt"
        if not path.is_file():
            return ""
        try:
            return path.read_text(encoding="utf-8").strip(" \n")
        except OSError:
            return ""

    @property
    def cookies(self) -> list[Cookie]:
        """Expose cookie records for inspection by a parser.

        Returns:
            The jar's live list, including any expired records still in it.
            Treat this list and its records as read-only.
        """
        self._sync_config()
        return self._cookies

    @property
    def cookies_str(self) -> str:
        """Serialize unexpired cookies across all domains and paths.

        Use get_cookie_header_for_url() to select cookies for an HTTP request.

        Returns:
            A semicolon-separated string, or an empty string when every cookie
            has expired or the jar is empty.
        """
        return "; ".join(
            f"{cookie.name}={cookie.value}"
            for cookie in self.cookies
            if not cookie.is_expired()
        )

    @property
    def cookie_file(self) -> Path | None:
        """Generate or reuse the Netscape cookie file for a downloader.

        The jar writes the file on first access and reuses it until the
        configuration changes or the file is removed.

        Returns:
            A local file path, or None if the configuration is empty or the
            jar has no unexpired cookies.

        Raises:
            OSError: The cookie file could not be removed or written.
        """
        self._sync_config()
        if not self._raw_cookies or not any(
            not cookie.is_expired() for cookie in self._cookies
        ):
            return None
        if not self._cookie_file.is_file():
            self._save_to_file()
        return self._cookie_file

    def get(
        self, path: str = "/", secure: bool = True, domain: str | None = None
    ) -> dict[str, str]:
        """Select one matching value per cookie name for a request.

        Args:
            path: Request path, excluding the query string.
            secure: Whether the request uses HTTPS.
            domain: Request host, or None to use the jar's default domain.

        Returns:
            A dictionary of unexpired cookies. When names repeat, the match
            with the longest cookie path wins.
        """
        cookies: dict[str, str] = {}
        for cookie in self._ordered_matching_cookies(
            path=path, secure=secure, domain=domain
        ):
            cookies.setdefault(cookie.name, cookie.value)
        return cookies

    def get_cookie_header(
        self, path: str = "/", secure: bool = True, domain: str | None = None
    ) -> str:
        """Build the Cookie header value for explicit request components.

        Args:
            path: Request path, excluding the query string.
            secure: Whether the request uses HTTPS.
            domain: Request host, or None to use the jar's default domain.

        Returns:
            A header value ordered by descending cookie path length, or an
            empty string if no cookies match. Duplicate names are preserved.
        """
        cookies = self._ordered_matching_cookies(
            path=path, secure=secure, domain=domain
        )
        return "; ".join(f"{cookie.name}={cookie.value}" for cookie in cookies)

    def get_cookie_header_for_url(self, url: str) -> str:
        """Build the Cookie header value for an absolute request URL.

        Args:
            url: Target URL supplying the host, path, and scheme.

        Returns:
            The matching header value, or an empty string if no cookies
            match or the URL has no host.

        Raises:
            ValueError: The URL contains a malformed host.
        """
        parsed = urlparse(url)
        if not parsed.hostname:
            return ""
        return self.get_cookie_header(
            domain=parsed.hostname,
            path=parsed.path or "/",
            secure=parsed.scheme == "https",
        )

    def _ordered_matching_cookies(
        self, path: str = "/", secure: bool = True, domain: str | None = None
    ) -> list[Cookie]:
        request_domain = (domain or self.domain).lower()
        return sorted(
            (
                cookie
                for cookie in self.cookies
                if cookie.match(request_domain, path, secure)
            ),
            key=lambda cookie: len(cookie.path),
            reverse=True,
        )

    @staticmethod
    def _parse_netscape_cookie_line(line: str) -> Cookie | None:
        if not line.strip():
            return None

        line = line.lstrip()
        if line.startswith("#") and not line.startswith("#HttpOnly_"):
            return None

        if line.startswith("#HttpOnly_"):
            line = line.removeprefix("#HttpOnly_")

        parts = line.split("\t")
        if len(parts) != 7:
            return None

        domain, include_subdomains, path, secure, expires, name, value = parts
        if not domain or not path or not name:
            return None
        if path[0] != "/":
            return None
        if any(sep in domain for sep in ("=", ";")):
            return None
        if any(char.isspace() for char in domain):
            return None
        if any(sep in name for sep in ("=", ";")):
            return None
        if any(char.isspace() for char in name):
            return None
        if include_subdomains.upper() not in {"TRUE", "FALSE"}:
            return None
        if secure.upper() not in {"TRUE", "FALSE"}:
            return None

        try:
            expires_at = int(expires) if expires else 0
        except ValueError:
            return None

        domain = domain.lstrip(".")
        if include_subdomains.upper() == "TRUE":
            domain = f".{domain}"
        return Cookie(domain, path, name, value, secure.upper() == "TRUE", expires_at)

    def _load_from_cookies_str(self, cookies_str: str) -> None:
        cookies_str = cookies_str.strip()
        if cookies_str[:7].casefold() == "cookie:":
            cookies_str = cookies_str[7:].strip()
        if not cookies_str:
            return

        lines = cookies_str.splitlines()
        netscape_cookies = [
            cookie
            for line in lines
            if (cookie := self._parse_netscape_cookie_line(line)) is not None
        ]
        if netscape_cookies or any(
            line.strip().casefold() == "# netscape http cookie file" for line in lines
        ):
            self._cookies.extend(netscape_cookies)
            return

        for item in "".join(lines).split(";"):
            name, separator, value = item.partition("=")
            if not separator or not name.strip():
                continue
            self._cookies.append(
                Cookie(
                    domain=f".{self.domain}",
                    path="/",
                    name=name.strip(),
                    value=value.strip(),
                    secure=True,
                    expires=0,
                )
            )

    def _save_to_file(self) -> None:
        cj = cookiejar.MozillaCookieJar(self._cookie_file)

        for c in self._cookies:
            if c.is_expired():
                continue
            cj.set_cookie(
                cookiejar.Cookie(
                    version=0,
                    name=c.name,
                    value=c.value,
                    port=None,
                    port_specified=False,
                    domain=c.domain,
                    domain_specified=True,
                    domain_initial_dot=c.domain.startswith("."),
                    path=c.path,
                    path_specified=True,
                    secure=c.secure,
                    expires=c.expires or None,
                    discard=c.expires == 0,
                    comment=None,
                    comment_url=None,
                    rest={"HttpOnly": ""},
                    rfc2109=False,
                )
            )

        cj.save(ignore_discard=True, ignore_expires=True)

    def update_from_response(self, set_cookie_headers: list[str]) -> None:
        """Merge Set-Cookie headers into the current in-memory jar.

        A missing Domain uses the jar's default domain and its subdomains.
        A missing Path uses the root path. Call this only for trusted platform
        responses. Updates last until the configured cookie text changes or
        the jar is discarded.

        Args:
            set_cookie_headers: Individual Set-Cookie header values.

        Raises:
            CookieError: A header has malformed cookie attributes.
        """
        if not set_cookie_headers:
            return

        cookies = self.cookies
        added = changed = unchanged = 0

        for header in set_cookie_headers:
            sc = SimpleCookie()
            sc.load(header)

            for name, morsel in sc.items():
                value = morsel.value
                path = morsel["path"] or "/"
                domain = morsel["domain"] or f".{self.domain}"
                secure = bool(morsel["secure"])

                expires = 0
                if morsel["expires"]:
                    try:
                        expires = int(
                            time.mktime(
                                time.strptime(
                                    morsel["expires"], "%a, %d-%b-%Y %H:%M:%S %Z"
                                )
                            )
                        )
                    except (ValueError, OverflowError):
                        logger.debug("Ignoring invalid cookie expiration")

                existing = next(
                    (
                        c
                        for c in cookies
                        if c.name == name and c.domain == domain and c.path == path
                    ),
                    None,
                )

                if existing:
                    if (
                        existing.value == value
                        and existing.secure == secure
                        and existing.expires == expires
                    ):
                        unchanged += 1
                        continue

                    existing.value = value
                    existing.secure = secure
                    existing.expires = expires
                    changed += 1
                else:
                    cookies.append(
                        Cookie(
                            domain=domain,
                            path=path,
                            name=name,
                            value=value,
                            secure=secure,
                            expires=expires,
                        )
                    )
                    added += 1

        if added or changed:
            cookies[:] = [cookie for cookie in cookies if not cookie.is_expired()]
        logger.debug(
            "Processed %d Set-Cookie headers (%d added, %d updated, %d unchanged)",
            len(set_cookie_headers),
            added,
            changed,
            unchanged,
        )


def is_safe_cookie_value(value: object, *, max_length: int = 4096) -> bool:
    """Check that a platform credential can be placed in a header.

    Args:
        value: Candidate cookie value.
        max_length: Maximum accepted value length.

    Returns:
        Whether the value is a nonempty printable header fragment.
    """
    return (
        isinstance(value, str)
        and 0 < len(value) <= max_length
        and value.isascii()
        and value.isprintable()
        and ";" not in value
    )


def cookie_header_from_jar(
    jar: Iterable[cookiejar.Cookie],
    names: tuple[str, ...],
    *,
    domain_allowed: Callable[[str], bool],
    required_names: Collection[str] = (),
    value_allowed: Callable[[str], bool] = is_safe_cookie_value,
) -> str:
    """Serialize only the account cookies requested by a platform.

    Args:
        jar: Cookies collected during the exchange.
        names: Allowed names in output order.
        domain_allowed: Predicate matching cookie domains.
        required_names: Cookie names required for a complete credential.
        value_allowed: Predicate validating cookie values.

    Returns:
        Serialized Cookie header, or an empty string if a required name is absent.
    """
    values = {
        cookie.name: cookie.value
        for cookie in jar
        if cookie.name in names
        and domain_allowed(cookie.domain)
        and cookie.value is not None
        and value_allowed(cookie.value)
        and not cookie.is_expired()
    }
    if any(name not in values for name in required_names):
        return ""
    return "; ".join(f"{name}={values[name]}" for name in names if name in values)


def parse_cookie_header(raw: str) -> list[tuple[str, str]]:
    """Read semicolon-delimited pairs from configured Cookie text.

    Args:
        raw: Header value or copied Cookie header.

    Returns:
        Parsed cookie pairs.
    """
    raw = raw.strip()
    if raw[:7].casefold() == "cookie:":
        raw = raw[7:].strip()
    pairs = []
    for part in raw.split(";"):
        name, separator, value = part.strip().partition("=")
        if separator and name and name.isascii() and name.isprintable() and value:
            pairs.append((name, value))
    return pairs
