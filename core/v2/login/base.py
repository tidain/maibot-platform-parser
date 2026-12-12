"""Define HTTP QR login providers and their protocol types."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum

import httpx

from ..config import PluginConfig


class PlatformLoginError(ValueError):
    """Indicate a platform login protocol failure."""


class PlatformVerificationRequired(PlatformLoginError):
    """Indicate that the platform requires an extra verification step."""


class PlatformBrowserCookieRequired(PlatformLoginError):
    """Indicate that the platform requires an identifier from its browser session."""


class LoginPollState(StrEnum):
    """Represent the result of one platform poll."""

    WAITING = "waiting"
    SCANNED = "scanned"
    SUCCESS = "success"
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True)
class PlatformUser:
    """Hold the account fields returned by a platform's identity endpoint."""

    user_id: str = ""
    display_name: str = ""


@dataclass(frozen=True, slots=True)
class QRLoginChallenge:
    """Hold the platform challenge and its QR image."""

    session_key: str = field(repr=False)
    image_bytes: bytes = field(repr=False)
    expires_in_seconds: int


@dataclass(frozen=True, slots=True)
class LoginPollResult:
    """Hold a poll state and the credential issued on confirmation."""

    state: LoginPollState
    cookie_header: str = field(default="", repr=False)


class QRLoginProvider(ABC):
    """Use an isolated HTTP client for a single login or account check."""

    name: str
    display_name: str
    required_cookies: tuple[str, ...] = ()

    @abstractmethod
    async def create_qr_challenge(self) -> QRLoginChallenge:
        """Start a new QR login.

        Returns:
            The QR image, session key, and validity period.
        """

    @abstractmethod
    async def poll_qr_status(self, session_key: str) -> LoginPollResult:
        """Check the status of the current QR challenge.

        Args:
            session_key: Platform session key returned with the challenge.

        Returns:
            The current state and any newly issued credentials.
        """

    @abstractmethod
    async def get_current_user(self, cookie_header: str) -> PlatformUser | None:
        """Look up the account associated with a credential.

        Args:
            cookie_header: Cookie header value for the account request.

        Returns:
            The account identity, or None if it cannot be verified.
        """

    def __init__(
        self,
        config: PluginConfig,
        *,
        client: httpx.AsyncClient | None = None,
        headers: dict[str, str] | None = None,
        follow_redirects: bool = False,
    ) -> None:
        item = getattr(config.parser, self.name)
        self._owns_client = client is None
        self._client = (
            client
            if client is not None
            else httpx.AsyncClient(
                headers=headers,
                follow_redirects=follow_redirects,
                timeout=config.network.common_timeout or 15,
                proxy=(config.network.proxy or None) if item.use_proxy else None,
            )
        )

    async def aclose(self) -> None:
        """Close the HTTP client created by the provider."""
        if self._owns_client:
            await self._client.aclose()


async def read_login_response_body(
    response: httpx.Response, *, limit: int, platform: str
) -> bytes:
    """Read a bounded login response.

    Args:
        response: Streaming HTTP response.
        limit: Maximum accepted decoded body length.
        platform: Platform name used in the error.

    Returns:
        Response body bytes.

    Raises:
        PlatformLoginError: The response body exceeds the limit.
    """
    content = bytearray()
    async for chunk in response.aiter_bytes():
        if len(content) + len(chunk) > limit:
            raise PlatformLoginError(
                f"{platform} login response exceeded the size limit"
            )
        content.extend(chunk)
    return bytes(content)
