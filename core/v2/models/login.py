"""Define the events and credential exchanged during platform login."""

from dataclasses import dataclass
from enum import StrEnum


class LoginStatus(StrEnum):
    """Status reported by a platform login flow."""

    QR_READY = "qr_ready"
    SCANNED = "scanned"
    SUCCESS = "success"
    EXPIRED = "expired"
    TIMEOUT = "timeout"
    FAILED = "failed"
    CREDENTIALS_REJECTED = "credentials_rejected"
    VERIFICATION_REQUIRED = "verification_required"
    BROWSER_COOKIE_REQUIRED = "browser_cookie_required"
    SAVE_FAILED = "save_failed"
    BUSY = "busy"


@dataclass(frozen=True, slots=True)
class LoginEvent:
    """Login status and the PNG image for a QR-ready event."""

    status: LoginStatus
    qr_code: bytes | None = None


@dataclass(frozen=True, slots=True, repr=False)
class LoginCredential:
    """Carry confirmed cookie text from a platform to the login service."""

    cookies: str
