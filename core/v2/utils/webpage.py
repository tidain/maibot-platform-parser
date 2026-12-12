"""Fetch public pages within a fixed HTTPS domain scope."""

from urllib.parse import urljoin

from aiohttp import ClientResponse, ClientSession

from ..exception import ContentUnavailableError, ParseException
from .url import is_trusted_https_url

MOBILE_PAGE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0.0.0 Mobile Safari/537.36"
    )
}


async def read_page_body(response: ClientResponse) -> bytearray:
    """Read a public page or detail response within the shared size limit.

    Args:
        response: The open HTTP response.

    Returns:
        The decoded transfer body.

    Raises:
        ParseException: The response exceeds the size limit.
    """
    body = bytearray()
    async for chunk in response.content.iter_chunked(64 * 1024):
        body.extend(chunk)
        if len(body) > 4 * 1024 * 1024:
            raise ParseException("网页内容过大")
    return body


async def fetch_public_page(
    session: ClientSession,
    url: str,
    domains: tuple[str, ...],
    *,
    headers: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Fetch a bounded public page and follow trusted redirects.

    Args:
        session: Parser session for the request.
        url: Initial HTTPS page URL.
        domains: Allowed hosts and their subdomains.
        headers: Optional public request headers.

    Returns:
        The decoded page and its final URL.

    Raises:
        ParseException: The response exceeds the page or redirect limits.
        ContentUnavailableError: The page is missing or redirects off site.
    """
    for _ in range(6):
        if not is_trusted_https_url(url, domains):
            raise ContentUnavailableError("网页跳转到不受支持的地址")
        async with session.get(url, headers=headers, allow_redirects=False) as response:
            if response.status in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                if not location:
                    raise ContentUnavailableError("网页没有提供跳转地址")
                url = urljoin(url, location)
                continue
            if response.status in {404, 410}:
                raise ContentUnavailableError("网页不存在或已下架")
            response.raise_for_status()
            body = await read_page_body(response)
            return body.decode(response.charset or "utf-8", errors="replace"), url
    raise ParseException("网页跳转次数过多")
