"""Name cached media files and detect file extensions."""

from hashlib import md5
from mimetypes import guess_extension
from pathlib import Path
from urllib.parse import urlparse

_MIME_SUFFIXES: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/avif": ".avif",
    "image/heic": ".heic",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
    "audio/wav": ".wav",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "application/pdf": ".pdf",
}

_FTYP_BRANDS: dict[bytes, str] = {
    b"heic": ".heic",
    b"heix": ".heic",
    b"mif1": ".heic",
    b"M4A ": ".m4a",
    b"isom": ".mp4",
    b"iso2": ".mp4",
    b"mp41": ".mp4",
    b"mp42": ".mp4",
    b"avc1": ".mp4",
    b"qt  ": ".mov",
}


def generate_file_name(url: str, default_suffix: str = "") -> str:
    """Generate a stable file name for a download.

    Args:
        url: Resource URL, including any query parameters.
        default_suffix: File suffix to use when the URL path has none.

    Returns:
        The hashed URL followed by the selected suffix.
    """
    suffix = Path(urlparse(url).path).suffix or default_suffix
    url_hash = md5(url.encode()).hexdigest()[:16]
    return f"{url_hash}{suffix}"


def detect_header_suffix(header: bytes) -> str | None:
    """Infer a media suffix from the leading payload bytes.

    Args:
        header: First bytes of the downloaded payload.

    Returns:
        A file suffix with its leading dot, or None when the format is unknown.
    """
    if header.startswith(b"%PDF-"):
        return ".pdf"
    if header.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return ".webp"
    if header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return ".wav"
    if header.startswith(b"BM"):
        return ".bmp"
    if header.startswith(b"fLaC"):
        return ".flac"
    if header.startswith(b"ID3"):
        return ".mp3"
    if header.startswith(b"OggS") and b"OpusHead" in header:
        return ".opus"
    if header[4:8] == b"ftyp":
        return _FTYP_BRANDS.get(header[8:12])
    return None


def detect_file_suffix(path: Path, *, content_type: str | None = None) -> str | None:
    """Infer a file extension from the payload header and HTTP metadata.

    Args:
        path: Local file to inspect.
        content_type: Content-Type supplied by the HTTP response, if available.

    Returns:
        A file extension with its leading dot, or None if the format is unknown.
    """
    try:
        with path.open("rb") as file:
            header = file.read(64)
    except OSError:
        header = b""

    if suffix := detect_header_suffix(header):
        return suffix

    mime = (content_type or "").partition(";")[0].strip().lower()
    if mime in {"", "application/octet-stream", "binary/octet-stream"}:
        return None
    return _MIME_SUFFIXES.get(mime) or guess_extension(mime)
