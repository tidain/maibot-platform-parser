"""Validate URLs against platform host allowlists."""

from collections.abc import Collection
from urllib.parse import urlsplit


def host_matches(hostname: str, suffixes: Collection[str]) -> bool:
    """Match a host against explicitly allowed DNS suffixes.

    Args:
        hostname: Host or cookie domain to check.
        suffixes: Allowed domains, optionally with a leading dot.

    Returns:
        Whether the host belongs to an allowed domain.
    """
    host = hostname.lstrip(".").lower()
    return bool(host) and any(
        host == suffix or host.endswith(f".{suffix}")
        for raw in suffixes
        if (suffix := raw.lstrip(".").lower())
    )


def is_trusted_https_url(
    url: str, host_suffixes: Collection[str], *, allow_fragment: bool = True
) -> bool:
    """Validate a platform-supplied HTTPS URL before requesting it.

    Args:
        url: Candidate URL.
        host_suffixes: Allowed domains.
        allow_fragment: Whether the URL may contain a fragment.

    Returns:
        Whether the URL is within the allowed scope.
    """
    if not url or any(character.isspace() or character == "\\" for character in url):
        return False
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and parsed.username is None
        and parsed.password is None
        and port in {None, 443}
        and (allow_fragment or not parsed.fragment)
        and host_matches(parsed.hostname or "", host_suffixes)
    )
