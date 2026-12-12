"""Convert a platform QR login into service events."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
from io import BytesIO

import httpx
import qrcode
from PIL import Image

import logging

logger = logging.getLogger("plugin.multi_platform_parser.v2")

from ..config import PluginConfig
from ..models import LoginEvent, LoginStatus
from ..models.login import LoginCredential
from ..utils.cookie import is_safe_cookie_value, parse_cookie_header
from .base import (
    LoginPollState,
    PlatformBrowserCookieRequired,
    PlatformLoginError,
    PlatformVerificationRequired,
    QRLoginProvider,
)


class QRLogin:
    """Bridge a platform provider to the existing login service."""

    def __init__(
        self, config: PluginConfig, provider_type: type[QRLoginProvider]
    ) -> None:
        self._config = config
        self._provider_type = provider_type

    async def run(self) -> AsyncGenerator[LoginEvent | LoginCredential, None]:
        """Poll a QR code until the platform confirms or rejects it.

        Yields:
            Login events and the credential issued by a confirmed sign-in.
        """
        try:
            async with aclosing(self._provider_type(self._config)) as provider:
                challenge = await provider.create_qr_challenge()
                loop = asyncio.get_running_loop()
                deadline = loop.time() + challenge.expires_in_seconds
                with Image.open(
                    BytesIO(challenge.image_bytes), formats=("PNG", "JPEG", "WEBP")
                ) as image:
                    if max(image.size) > 2048:
                        raise PlatformLoginError("Oversized QR image")
                    output = BytesIO()
                    image.save(output, format="PNG")
                yield LoginEvent(LoginStatus.QR_READY, qr_code=output.getvalue())
                scanned = False
                while (remaining := deadline - loop.time()) > 0:
                    poll = await asyncio.wait_for(
                        provider.poll_qr_status(challenge.session_key), remaining
                    )
                    if poll.state is LoginPollState.SUCCESS:
                        if poll.cookie_header:
                            yield LoginCredential(poll.cookie_header)
                        else:
                            yield LoginEvent(LoginStatus.CREDENTIALS_REJECTED)
                        return
                    if poll.state is LoginPollState.EXPIRED:
                        yield LoginEvent(LoginStatus.EXPIRED)
                        return
                    if poll.state is LoginPollState.SCANNED and not scanned:
                        scanned = True
                        yield LoginEvent(LoginStatus.SCANNED)
                    await asyncio.sleep(min(2, max(0, deadline - loop.time())))
                yield LoginEvent(LoginStatus.EXPIRED)
        except PlatformVerificationRequired:
            yield LoginEvent(LoginStatus.VERIFICATION_REQUIRED)
        except PlatformBrowserCookieRequired:
            yield LoginEvent(LoginStatus.BROWSER_COOKIE_REQUIRED)
        except TimeoutError:
            yield LoginEvent(LoginStatus.TIMEOUT)
        except (
            ValueError,
            OSError,
            ImportError,
            httpx.HTTPError,
            Image.DecompressionBombError,
        ) as exc:
            logger.warning(
                "%s QR login failed (%s)", self._provider_type.name, type(exc).__name__
            )
            yield LoginEvent(LoginStatus.FAILED)

    async def check(self, raw: str) -> bool | None:
        """Check configured credentials with the platform's account endpoint.

        Args:
            raw: Configured Cookie header.

        Returns:
            True for a verified account, False for missing or rejected
            credentials, or None when the result is inconclusive.
        """
        cookies = dict(parse_cookie_header(raw))
        if any(
            not is_safe_cookie_value(cookies.get(name))
            for name in self._provider_type.required_cookies
        ):
            return False
        if not cookies or not all(
            is_safe_cookie_value(value) for value in cookies.values()
        ):
            return False
        header = "; ".join(f"{name}={value}" for name, value in cookies.items())
        try:
            async with aclosing(self._provider_type(self._config)) as provider:
                user = await provider.get_current_user(header)
        except httpx.HTTPStatusError as exc:
            return False if exc.response.status_code == 401 else None
        return True if user is not None else None


def render_login_qr_png(value: str) -> bytes:
    """Render a verified platform login URL as a QR image.

    Args:
        value: Platform login URL.

    Returns:
        PNG image bytes.
    """
    with BytesIO() as output:
        qrcode.make(value).save(output)
        return output.getvalue()
