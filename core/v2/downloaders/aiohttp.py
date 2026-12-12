"""Download media over HTTP using aiohttp."""

from asyncio import ensure_future, gather, timeout
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

import aiofiles
from aiohttp import ClientError, ClientSession, ClientTimeout
from tqdm.asyncio import tqdm

from ..config import PluginConfig
from ..constants import COMMON_HEADER
from ..exception import SizeLimitException, ZeroSizeException
from ..models import MediaSource
from ..utils.media_files import generate_file_name
from ..utils.transcode import merge_av
from .base import BaseDownloader
from .common import defer_media, download_http


class AiohttpDownloader(BaseDownloader):
    """Stream media files using a reusable aiohttp session.

    Args:
        config: Plugin configuration for storage, limits, and retries.
        headers: Default request headers.
        proxy: Proxy URL, or None to connect directly.
        timeout: Override for callers that manage a separate download deadline.
    """

    def __init__(
        self,
        config: PluginConfig,
        *,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
        timeout: ClientTimeout | None = None,
    ) -> None:
        self.cfg = config
        self.default_headers = (COMMON_HEADER if headers is None else headers).copy()
        self.proxy = proxy or None
        self._timeout = (
            timeout
            if timeout is not None
            else ClientTimeout(total=config.network.download_timeout)
        )
        self._client: ClientSession | None = None

    @property
    def client(self) -> ClientSession:
        """Return the HTTP session, creating it on first access."""
        if self._client is None:
            self._client = ClientSession(
                proxy=self.proxy,
                timeout=self._timeout,
            )
        return self._client

    async def close(self) -> None:
        """Close the session if a download opened it."""
        if self._client is not None:
            await self._client.close()
            self._client = None

    def download(
        self,
        url: str,
        *,
        file_name: str | None = None,
        default_suffix: str = "",
        headers: dict[str, str] | None = None,
        backup_urls: tuple[str, ...] = (),
        retries: int | None = None,
    ) -> MediaSource:
        """Create a deferred download for a direct media URL.

        Args:
            url: Primary media URL.
            file_name: Cache filename, generated from the URL when omitted.
            default_suffix: Extension to use when other format information is unavailable.
            headers: Request headers that replace downloader defaults.
            backup_urls: Alternate URLs in preference order.
            retries: Retry limit, defaulting to the configured network limit.

        Returns:
            The media source for the cached file.
        """
        request_headers = self.default_headers if headers is None else headers
        return download_http(
            url,
            self.cfg.temp_dir,
            partial(self._download_once, headers=request_headers),
            file_name=file_name,
            default_suffix=default_suffix,
            retries=self.cfg.network.download_retry_times
            if retries is None
            else retries,
            retryable_errors=(ClientError, TimeoutError),
            backup_urls=backup_urls,
        )

    async def _download_once(
        self, url: str, path: Path, *, headers: dict[str, str]
    ) -> str | None:
        """Stream one response to the temporary path supplied by the cache.

        Args:
            url: The media URL to fetch.
            path: The temporary file to write.
            headers: HTTP request headers.

        Returns:
            The Content-Type of the downloaded response, if supplied.

        Raises:
            ClientError: The HTTP response is unsuccessful or incomplete.
            SizeLimitException: The decoded body exceeds the configured size.
            ZeroSizeException: The server declares an empty response.
        """

        async with self.client.get(
            url, headers=headers, allow_redirects=True
        ) as response:
            response.raise_for_status()
            content_length = (
                response.content_length
                if response.headers.get("Content-Encoding", "identity").lower()
                == "identity"
                else None
            )
            max_bytes = self.cfg.max_size
            if content_length == 0:
                raise ZeroSizeException
            if content_length and content_length > max_bytes:
                raise SizeLimitException

            downloaded = 0
            with tqdm(
                total=content_length,
                unit="B",
                unit_scale=True,
                unit_divisor=1024,
                dynamic_ncols=True,
                colour="green",
            ) as bar:
                async with aiofiles.open(path, "wb") as file:
                    async for chunk in response.content.iter_chunked(1024 * 1024):
                        downloaded += len(chunk)
                        if downloaded > max_bytes:
                            raise SizeLimitException
                        await file.write(chunk)
                        bar.update(len(chunk))

            if content_length and downloaded < content_length:
                raise ClientError(
                    f"HTTP payload incomplete {downloaded}/{content_length}"
                )
            return response.headers.get("Content-Type")

    async def download_imgs_without_raise(
        self,
        urls: list[str],
        *,
        headers: dict[str, str] | None = None,
    ) -> list[Path]:
        paths_or_errs = await gather(
            *(
                self.download(url, default_suffix=".jpg", headers=headers)
                for url in urls
            ),
            return_exceptions=True,
        )
        return [p for p in paths_or_errs if isinstance(p, Path)]

    @defer_media()
    async def download_av_and_merge(
        self,
        v_url: str,
        a_url: str,
        *,
        output_path: Path,
        headers: dict[str, str] | None = None,
        video_backups: tuple[str, ...] = (),
        audio_backups: tuple[str, ...] = (),
        check_total_size: bool = False,
    ) -> Path:
        """Download and merge separate video and audio streams.

        Args:
            v_url: Primary video URL.
            a_url: Primary audio URL.
            output_path: Destination for the merged media.
            headers: Request headers for both streams.
            video_backups: Alternate URLs for the video stream.
            audio_backups: Alternate URLs for the audio stream.
            check_total_size: Check the combined track size before downloading.

        Returns:
            Path to the merged media.
        """
        if check_total_size:
            request_headers = self.default_headers if headers is None else headers

            async def probe(url: str) -> int:
                try:
                    async with (
                        timeout(3),
                        self.client.head(
                            url,
                            headers={**request_headers, "Accept-Encoding": "identity"},
                            allow_redirects=True,
                        ) as response,
                    ):
                        if (
                            response.status == 200
                            and response.headers.get(
                                "Content-Encoding", "identity"
                            ).lower()
                            == "identity"
                            and response.content_length
                        ):
                            return response.content_length
                except (ClientError, TimeoutError):
                    pass
                return 0

            sizes = await gather(probe(v_url), probe(a_url))
            if sum(sizes) > self.cfg.max_size:
                raise SizeLimitException

        # Stage the tracks per merge so cleanup never removes another caller's input.
        with TemporaryDirectory(dir=self.cfg.temp_dir) as directory:
            staging_dir = Path(Path(directory).name)
            video_name = generate_file_name(v_url, ".mp4")
            audio_name = generate_file_name(a_url, ".mp3")
            video = ensure_future(
                self.download(
                    v_url,
                    file_name=str(staging_dir / f"video-{video_name}"),
                    headers=headers,
                    backup_urls=video_backups,
                )
            )
            audio = ensure_future(
                self.download(
                    a_url,
                    file_name=str(staging_dir / f"audio-{audio_name}"),
                    headers=headers,
                    backup_urls=audio_backups,
                )
            )
            try:
                v_path, a_path = await gather(video, audio)
            finally:
                for task in (video, audio):
                    if not task.done():
                        task.cancel()
                await gather(video, audio, return_exceptions=True)
            await merge_av(v_path=v_path, a_path=a_path, output_path=output_path)
        return output_path
