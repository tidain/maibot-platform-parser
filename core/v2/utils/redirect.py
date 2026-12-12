"""Resolve HTTP redirect targets."""

from asyncio import sleep

from aiohttp import ClientError, ClientSession

from ..constants import COMMON_HEADER
from ..exception import RedirectException


async def resolve_redirect(
    session: ClientSession,
    url: str,
    *,
    retries: int,
    headers: dict[str, str] | None = None,
    proxy: str | None = None,
    follow_redirects: bool = False,
) -> str:
    """Resolve the first redirect or follow redirects to the final URL.

    Args:
        session: HTTP session owned by the caller.
        url: Link to resolve, with HTTPS assumed when the scheme is omitted.
        retries: Number of retries after the initial request.
        headers: Request headers, defaulting to the common browser headers.
        proxy: Proxy URL for the request.
        follow_redirects: Whether to follow redirects instead of reading Location.

    Returns:
        The first Location value or the final URL. A response without a
        redirect returns the request URL.

    Raises:
        RedirectException: The request could not be completed successfully.
    """
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"
    headers = headers or COMMON_HEADER.copy()

    for attempt in range(retries + 1):
        try:
            async with session.get(
                url, headers=headers, allow_redirects=follow_redirects, proxy=proxy
            ) as response:
                if response.status >= 400:
                    raise ClientError(
                        f"Redirect check failed: {response.status} {response.reason}"
                    )
                if follow_redirects:
                    return str(response.url)
                return response.headers.get("Location", url)
        except (ClientError, TimeoutError) as exc:
            if attempt == retries:
                raise RedirectException() from exc
            await sleep(1 + attempt)
    raise RedirectException()
