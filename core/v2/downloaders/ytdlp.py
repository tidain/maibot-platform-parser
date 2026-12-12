"""Extract metadata and download media with yt-dlp."""

import asyncio
from asyncio import to_thread
from collections import OrderedDict
from contextlib import suppress
from gc import collect
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from traceback import clear_frames
from typing import Any

import yt_dlp
from msgspec import Struct, convert
from yt_dlp.utils import DownloadCancelled, DownloadError

import logging

logger = logging.getLogger("plugin.multi_platform_parser.v2")

from ..config import PluginConfig
from ..constants import COMMON_HEADER
from ..exception import (
    DownloadException,
    DurationLimitException,
    ParseException,
    SizeLimitException,
)
from ..utils.media_files import generate_file_name
from ..utils.transcode import write_mp4_with_aac_lc
from .base import BaseDownloader
from .common import defer_media


class YtDlpVideoInfo(Struct):
    title: str
    """标题"""
    channel: str
    """频道名称"""
    uploader: str
    """上传者 id"""
    duration: int
    """时长"""
    timestamp: int
    """发布时间戳"""
    thumbnail: str
    """封面图片"""
    description: str
    """简介"""
    channel_id: str
    """频道 id"""
    width: int | None = None
    height: int | None = None
    url: str = ""
    size: int = 0
    webpage_url: str | None = None

    @property
    def author_name(self) -> str:
        return f"{self.channel}@{self.uploader}"


class YtDlpDownloader(BaseDownloader):
    """Extract media metadata and load video on demand.

    Args:
        config: Plugin configuration.
        headers: Default request headers, copied at construction.
        proxy: Proxy URL for yt-dlp, or None to connect directly.
    """

    def __init__(
        self,
        config: PluginConfig,
        *,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
    ) -> None:
        self.cfg = config
        self.temp_dir = self.cfg.temp_dir
        self.default_headers = (COMMON_HEADER if headers is None else headers).copy()
        # An empty proxy disables yt-dlp's automatic proxy discovery.
        self.proxy = proxy or ""
        self.info_cache: OrderedDict[tuple[str, str | None, bool], YtDlpVideoInfo] = (
            OrderedDict()
        )

    @staticmethod
    def client(opts: dict[str, Any]) -> yt_dlp.YoutubeDL:
        """Create a yt-dlp client for a single operation.

        Args:
            opts: yt-dlp options for the operation.

        Returns:
            A client to use as a context manager.
        """
        if cookiefile := opts.get("cookiefile"):
            opts = opts.copy()
            try:
                # yt-dlp saves its session cookies when the client closes.
                contents = Path(cookiefile).read_text(encoding="utf-8")
            except FileNotFoundError:
                opts.pop("cookiefile")
            else:
                opts["cookiefile"] = StringIO(contents)
        return yt_dlp.YoutubeDL(opts)  # pyright: ignore[reportArgumentType]

    async def extract_info(
        self,
        url: str,
        *,
        cookiefile: Path | None = None,
        headers: dict[str, str] | None = None,
        format: str | None = None,
        node: bool = False,
    ) -> YtDlpVideoInfo:
        opts = {
            "quiet": True,
            "skip_download": True,
            "ignore_no_formats_error": True,
            "http_headers": self.default_headers if headers is None else headers,
            "proxy": self.proxy,
        }
        if cookiefile and cookiefile.is_file():
            opts["cookiefile"] = str(cookiefile)
        if format:
            opts["format"] = format
        if node:
            opts["js_runtimes"] = {"node": {}}
        with self.client(opts) as ydl:
            raw = await to_thread(ydl.extract_info, url, download=False)
            if not raw:
                raise ParseException("获取视频信息失败")
        # Merged formats describe two streams, so there is no single media URL.
        media_url = ""
        size = 0
        direct_url = raw.get("url")
        if (
            not raw.get("requested_formats")
            and raw.get("protocol") not in ("http_dash_segments", "mhtml")
            and isinstance(direct_url, str)
            and direct_url.startswith(("http://", "https://"))
        ):
            media_url = direct_url
            filesize = raw.get("filesize")
            if isinstance(filesize, int) and filesize > 0:
                size = filesize
        info = convert({**raw, "url": media_url, "size": size}, YtDlpVideoInfo)
        self.info_cache[url, format, node] = info
        if len(self.info_cache) > 20:
            self.info_cache.popitem(last=False)
        return info

    async def extract_raw(
        self,
        url: str,
        *,
        cookiefile: Path | None = None,
        headers: dict[str, str] | None = None,
        format: str | None = None,
        node: bool = False,
        no_warnings: bool = False,
    ) -> dict[str, Any] | None:
        """Extract the original yt-dlp metadata for platform-specific processing.

        Args:
            url: Page or media URL to inspect.
            cookiefile: Path to a Netscape-format cookie file.
            headers: HTTP headers used for extraction.
            format: Optional yt-dlp format selector.
            node: Enable the Node.js runtime.
            no_warnings: Suppress yt-dlp warning output.

        Returns:
            The extracted metadata, or None if no mapping was returned.
        """
        opts = {
            "quiet": True,
            "skip_download": True,
            "http_headers": self.default_headers if headers is None else headers,
            "proxy": self.proxy,
        }
        if cookiefile and cookiefile.is_file():
            opts["cookiefile"] = str(cookiefile)
        if format:
            opts["format"] = format
        if node:
            opts["js_runtimes"] = {"node": {}}
        if no_warnings:
            opts["no_warnings"] = True

        with self.client(opts) as ydl:
            raw = await to_thread(ydl.extract_info, url, download=False)
        return dict(raw) if isinstance(raw, dict) else None

    @defer_media()
    async def download(
        self,
        url: str,
        *,
        file_name: str | None = None,
        cookiefile: Path | None = None,
        headers: dict[str, str] | None = None,
        format: str | None = None,
        node: bool = False,
    ) -> Path:
        download_format = format or "best"
        info = self.info_cache.get((url, download_format, node))
        if info is None:
            info = await self.extract_info(
                url,
                cookiefile=cookiefile,
                headers=headers,
                format=download_format,
                node=node,
            )
        if info.duration > self.cfg.max_duration:
            raise DurationLimitException

        video_path = self.temp_dir / (file_name or generate_file_name(url, ".mp4"))
        if video_path.exists():
            return video_path

        opts = {
            "outtmpl": str(video_path),
            "merge_output_format": "mp4",
            # "format": f"bv[filesize<={info.duration // 10 + 10}M]+ba/b[filesize<={info.duration // 8 + 10}M]",
            # "format": "bv*[height<=720]+ba/b[height<=720]",
            "format": download_format,
            "postprocessors": [
                {"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}
            ],
            "http_headers": self.default_headers if headers is None else headers,
            "proxy": self.proxy,
        }
        if cookiefile and cookiefile.is_file():
            opts["cookiefile"] = str(cookiefile)
        if node:
            opts["js_runtimes"] = {"node": {}}

        with self.client(opts) as ydl:
            await to_thread(ydl.download, [url])
        return video_path

    @defer_media()
    async def download_video_relaxed(
        self,
        url: str,
        *,
        cookiefile: Path | None = None,
        headers: dict[str, str] | None = None,
        format: str | None = None,
        node: bool = False,
    ) -> Path:
        file_stem = generate_file_name(url)
        video_path = self.temp_dir / f"{file_stem}.mp4"
        if video_path.exists():
            return video_path

        opts = {
            "outtmpl": str(self.temp_dir / file_stem) + ".%(ext)s",
            "merge_output_format": "mp4",
            "format": format or None,
            "postprocessors": [
                {"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}
            ],
            "http_headers": self.default_headers if headers is None else headers,
            "proxy": self.proxy,
            "quiet": True,
            "no_warnings": True,
        }
        if not opts["format"]:
            opts.pop("format")
        if cookiefile and cookiefile.is_file():
            opts["cookiefile"] = str(cookiefile)
        if node:
            opts["js_runtimes"] = {"node": {}}

        with self.client(opts) as ydl:
            await to_thread(ydl.download, [url])
        if video_path.exists():
            return video_path

        candidates = sorted(self.cfg.temp_dir.glob(f"{file_stem}*.mp4"))
        if candidates:
            return candidates[0]
        raise DownloadException("yt-dlp 视频下载失败")

    @defer_media(direct_url=True)
    async def download_hls_video(
        self, url: str, *, video_name: str, legacy_cache_name: str | None = None
    ) -> Path:
        """Download an HLS media playlist and produce an MP4 for browser playback.

        Args:
            url: URL of the selected HLS media playlist.
            video_name: MP4 filename in the plugin cache.
            legacy_cache_name: Filename of a previously cached transport stream.

        Returns:
            Path to the complete MP4.

        Raises:
            DownloadException: The stream could not be downloaded or converted.
            SizeLimitException: The source or converted video exceeds the size limit.
        """
        video_path = self.temp_dir / video_name
        if video_path.is_file():
            if video_path.stat().st_size > self.cfg.max_size:
                raise SizeLimitException
            return video_path

        try:
            with TemporaryDirectory(dir=self.cfg.temp_dir) as directory:
                temp_dir = Path(directory)
                source = (
                    self.temp_dir / legacy_cache_name if legacy_cache_name else None
                )
                if source is None or not source.is_file():
                    source = temp_dir / "video.ts"
                    cancelled = Event()
                    download = asyncio.create_task(
                        to_thread(self._download_hls_stream, url, source, cancelled)
                    )
                    try:
                        await asyncio.shield(download)
                    except asyncio.CancelledError:
                        cancelled.set()
                        with suppress(DownloadException, OSError):
                            await download
                        raise

                if source.stat().st_size > self.cfg.max_size:
                    raise SizeLimitException
                output = temp_dir / "video.mp4"
                try:
                    await write_mp4_with_aac_lc(
                        source, output, stream_maps=("0:v:0", "0:a:0?")
                    )
                except RuntimeError as exc:
                    logger.warning(f"Could not remux HLS video: {exc}")
                    raise DownloadException("HLS 视频封装失败") from exc
                if output.stat().st_size > self.cfg.max_size:
                    raise SizeLimitException
                if not video_path.is_file():
                    output.replace(video_path)
        except OSError as exc:
            logger.warning(f"Could not prepare HLS video {video_name}: {exc!r}")
            raise DownloadException("HLS 视频下载失败") from exc
        return video_path

    def _download_hls_stream(self, url: str, path: Path, cancelled: Event) -> None:
        """Use yt-dlp's fragment downloader for an already selected playlist.

        Args:
            url: Direct URL of the HLS media playlist.
            path: Temporary path for the assembled stream.
            cancelled: Flag set when the caller stops waiting for the download.

        Raises:
            DownloadException: yt-dlp could not complete the download.
            SizeLimitException: The downloaded fragments exceed the limit.
        """
        too_large = Event()

        def check_progress(progress: dict) -> None:
            if progress.get("downloaded_bytes", 0) > self.cfg.max_size:
                too_large.set()
            if cancelled.is_set() or too_large.is_set():
                raise DownloadCancelled("HLS download stopped")

        retries = self.cfg.network.download_retry_times
        opts = {
            "outtmpl": str(path),
            "proxy": self.proxy,
            "socket_timeout": min(self.cfg.network.download_timeout, 60),
            "retries": retries,
            "fragment_retries": retries,
            "concurrent_fragment_downloads": 3,
            "skip_unavailable_fragments": False,
            "hls_use_mpegts": True,
            "fixup": "never",
            "quiet": True,
            "noprogress": True,
            "no_warnings": True,
            "progress_hooks": [check_progress],
        }
        failed = False
        try:
            with self.client(opts) as ydl:
                ydl.process_ie_result(
                    {
                        "id": path.stem,
                        "title": path.stem,
                        "formats": [
                            {
                                "url": url,
                                "ext": "ts",
                                "protocol": "m3u8_native",
                                "http_headers": self.default_headers,
                            }
                        ],
                    }
                )
        except (DownloadCancelled, DownloadError) as exc:
            clear_frames(exc.__traceback__)
            failed = True

        if failed:
            # Release yt-dlp's fragment progress callbacks and their open files.
            ydl = None
            collect()
        if cancelled.is_set():
            return
        if too_large.is_set():
            raise SizeLimitException
        if failed or not path.is_file() or not path.stat().st_size:
            raise DownloadException("HLS 视频下载失败")
