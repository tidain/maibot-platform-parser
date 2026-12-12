"""Run the Xiaoheihe web QR login flow."""

import asyncio
import io
import secrets
from collections.abc import AsyncGenerator
from contextlib import aclosing
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qsl, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout
from qrcode import make
from yarl import URL

import logging

logger = logging.getLogger("plugin.multi_platform_parser.v2")

from ...config import PluginConfig
from ...models import LoginEvent, LoginStatus
from ...models.login import LoginCredential
from .constants import API_BASE_URL
from .signature import sign_path

QR_PATH = "/account/get_qrcode_url/"
POLL_PATH = "/account/qr_state/"
PERMISSIONS_PATH = "/bbs/app/api/user/permission"
WEB_PARAMS = {
    "os_type": "web",
    "app": "web",
    "client_type": "web",
    "version": "999.0.4",
    "web_version": "2.5",
    "x_client_type": "web",
    "x_app": "heybox_website",
    "x_os_type": "Windows",
    "device_info": "Chrome",
    "_notip": "true",
}
COOKIE_ALIASES = {
    "pkey": ("pkey", "user_pkey", "key"),
    "heybox_id": (
        "heybox_id",
        "user_heybox_id",
        "heyboxid",
        "uid",
        "user_id",
        "userid",
    ),
    "x_xhh_tokenid": ("x_xhh_tokenid",),
}


class XiaoheiheLogin:
    """Confirm Xiaoheihe account cookies issued during QR login."""

    def __init__(self, config: PluginConfig, headers: dict[str, str]):
        self.headers = headers
        self.proxy = (
            (config.network.proxy or None)
            if config.parser.xiaoheihe.use_proxy
            else None
        )

    async def run(self) -> AsyncGenerator[LoginEvent | LoginCredential, None]:
        """Use one HTTP session and device ID to generate and poll a login QR code.

        Yields:
            A PNG QR code and subsequent login status updates.
        """
        try:
            async with ClientSession(
                headers=self.headers,
                proxy=self.proxy,
                timeout=ClientTimeout(total=15),
            ) as session:
                params = {**WEB_PARAMS, "device_id": secrets.token_hex(16)}
                async with session.get(
                    f"{API_BASE_URL}{QR_PATH}",
                    params={**params, **sign_path(QR_PATH)},
                ) as response:
                    response.raise_for_status()
                    payload = await response.json()
                result = payload.get("result") if isinstance(payload, dict) else None
                if not isinstance(result, dict):
                    raise ValueError("Invalid Xiaoheihe QR response")
                qr_url = result.get("qr_url")
                if not isinstance(qr_url, str) or not qr_url:
                    raise ValueError("Missing Xiaoheihe QR URL")
                poll_params = dict(parse_qsl(urlsplit(qr_url).query))
                if not poll_params:
                    raise ValueError("Missing Xiaoheihe QR poll parameters")
                lifetime = int(result.get("expire", 120))
                deadline = asyncio.get_running_loop().time() + lifetime
                with io.BytesIO() as buffer:
                    make(qr_url).save(buffer)
                    qr_code = buffer.getvalue()
                yield LoginEvent(LoginStatus.QR_READY, qr_code=qr_code)
                async with aclosing(
                    self._poll(
                        session,
                        {**params, **poll_params, "device_id": params["device_id"]},
                        deadline,
                    )
                ) as updates:
                    async for update in updates:
                        yield update
        except (ClientError, CookieError, OSError, TypeError, ValueError) as exc:
            logger.warning(f"Xiaoheihe QR login failed ({type(exc).__name__})")
            yield LoginEvent(LoginStatus.FAILED)

    async def _poll(
        self, session: ClientSession, params: dict[str, str], deadline: float
    ) -> AsyncGenerator[LoginEvent | LoginCredential, None]:
        """Poll until the QR code expires or an account confirms the login.

        Args:
            session: HTTP session used to request the QR code.
            params: Client parameters and the challenge contained in the QR URL.
            deadline: QR expiry measured by the event loop clock.

        Yields:
            Changes in scan status and the terminal result.
        """
        scanned = False
        loop = asyncio.get_running_loop()
        while loop.time() < deadline:
            await asyncio.sleep(min(2, max(0, deadline - loop.time())))
            if loop.time() >= deadline:
                break
            timeout = asyncio.timeout_at(deadline)
            try:
                async with timeout:
                    async with session.get(
                        f"{API_BASE_URL}{POLL_PATH}",
                        params={**params, **sign_path(POLL_PATH)},
                    ) as response:
                        response.raise_for_status()
                        payload = await response.json()
            except TimeoutError:
                if timeout.expired():
                    break
                raise
            result = payload.get("result") if isinstance(payload, dict) else None
            if not isinstance(result, dict):
                raise ValueError("Invalid Xiaoheihe QR poll response")
            state = str(result.get("state", result.get("error", ""))).lower()
            if state in {"ready", "scanned", "confirm", "scanned_waiting_confirm", "1"}:
                if not scanned:
                    scanned = True
                    yield LoginEvent(LoginStatus.SCANNED)
            elif state in {"ok", "success", "confirmed", "2"}:
                yield await self._confirm_credentials(
                    session, params["device_id"], result
                )
                return
            elif state in {"expired", "timeout", "3"}:
                yield LoginEvent(LoginStatus.EXPIRED)
                return
            elif state in {"failed", "-1"}:
                yield LoginEvent(LoginStatus.FAILED)
                return
        yield LoginEvent(LoginStatus.TIMEOUT)

    async def _confirm_credentials(
        self, session: ClientSession, device_id: str, result: dict
    ) -> LoginEvent | LoginCredential:
        """Verify the newly issued account cookies before accepting them.

        Args:
            session: HTTP session containing the cookies from the login exchange.
            device_id: Client identifier used to request the QR code.
            result: Body of the successful poll response.

        Returns:
            A rejection or the verified account cookies.

        Raises:
            ClientError: The permissions request could not be completed.
        """
        # Keep cookies valid at the API root because the parser calls multiple paths.
        cookies = {
            cookie.key: cookie.value
            for cookie in session.cookie_jar.filter_cookies(URL(API_BASE_URL)).values()
            if cookie.value
        }
        embedded = result.get("cookies")
        if isinstance(embedded, dict):
            for name, value in embedded.items():
                if isinstance(value, (str, int)) and value:
                    cookies.setdefault(name, str(value))

        sources = [
            cookies.copy(),
            result,
            result.get("user"),
            result.get("account"),
            result.get("profile"),
            result.get("account_detail"),
        ]
        for source in sources:
            if not isinstance(source, dict):
                continue
            for name, aliases in COOKIE_ALIASES.items():
                for alias in aliases:
                    value = source.get(alias)
                    if isinstance(value, (str, int)) and value:
                        cookies.setdefault(name, str(value))
                        break
        if not cookies.get("pkey") or not cookies.get("heybox_id"):
            return LoginEvent(LoginStatus.CREDENTIALS_REJECTED)

        morsels = SimpleCookie(cookies)
        if not await self._check_permissions(morsels, device_id):
            return LoginEvent(LoginStatus.CREDENTIALS_REJECTED)
        return LoginCredential(
            "; ".join(morsel.OutputString() for morsel in morsels.values())
        )

    async def check(self, raw: str) -> bool | None:
        """Validate a configured Xiaoheihe account.

        Args:
            raw: Configured cookie header.

        Returns:
            Whether the account is signed in, or None for an inconclusive response.
        """
        raw = raw.strip()
        if raw[:7].casefold() == "cookie:":
            raw = raw[7:].strip()
        try:
            cookies = SimpleCookie(raw)
        except CookieError:
            return False
        if not all(
            name in cookies and cookies[name].value for name in ("pkey", "heybox_id")
        ):
            return False
        token = cookies["x_xhh_tokenid"].value if "x_xhh_tokenid" in cookies else ""
        device_id = token[1:] if token.startswith("B") else secrets.token_hex(16)
        return await self._check_permissions(cookies, device_id)

    async def _check_permissions(
        self, cookies: SimpleCookie, device_id: str
    ) -> bool | None:
        """Check whether the permissions endpoint accepts the account.

        Args:
            cookies: Account cookies containing the user ID.
            device_id: Client device identifier.

        Returns:
            True for verified credentials, False for unauthorized credentials,
            or None for an inconclusive response.
        """
        async with ClientSession(
            headers=self.headers, proxy=self.proxy, timeout=ClientTimeout(total=15)
        ) as verification:
            async with verification.get(
                f"{API_BASE_URL}{PERMISSIONS_PATH}",
                params={
                    **WEB_PARAMS,
                    **sign_path(PERMISSIONS_PATH),
                    "device_id": device_id,
                    "heybox_id": cookies["heybox_id"].value,
                },
                cookies=cookies,
                allow_redirects=False,
            ) as response:
                if response.status == 401:
                    return False
                if response.status == 403:
                    return None
                response.raise_for_status()
                payload = await response.json(content_type=None)
        if not isinstance(payload, dict) or payload.get("status") not in (None, "ok"):
            return None
        permissions = payload.get("result", payload)
        # A successful response includes the account's permission fields.
        if (
            not isinstance(permissions, dict)
            or "bbs_basic_permission" not in permissions
        ):
            return None

        return True
