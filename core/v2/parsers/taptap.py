"""Parse public TapTap community posts."""

import json
from collections.abc import Iterator
from itertools import groupby
from re import Match, search
from typing import Any, ClassVar
from urllib.parse import urlencode, urljoin, urlsplit

from aiohttp import ClientError

import logging

logger = logging.getLogger("plugin.multi_platform_parser.v2")

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader, YtDlpDownloader
from ..exception import ContentUnavailableError, ParseException
from ..models import (
    Author,
    Content,
    ImageContent,
    MediaSource,
    ParseResult,
    Platform,
    SendGroup,
    TextContent,
    VideoContent,
)
from ..utils.media_files import generate_file_name
from ..utils.url import is_trusted_https_url
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle

_TAPTAP_URL = (
    r"(?<![\w.@/-])https?://(?:www\.)?taptap\.(?:cn|com)/"
    r"(?:moment|explore)/(?P<id>[1-9][0-9]{0,19})/?(?=$|[\s?#<>\])，。！？])"
)
_WEB_ORIGIN = "https://www.taptap.cn"
_WEB_CLIENT = "V=1&PN=WebApp&LANG=zh_CN&VN_CODE=93&VN=0.1.0&LOC=CN&PLT=PC"
_WEB_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}
_MEDIA_DOMAINS = ("taptap.cn", "taptap.com", "tapimg.com")


class TapTapParser(BaseParser):
    """Read a TapTap post and its attached media."""

    platform: ClassVar[Platform] = Platform("taptap", "TapTap")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)
        self.ytdlp = YtDlpDownloader(config, proxy=self.proxy)

    @handle("taptap.cn/", _TAPTAP_URL)
    @handle("taptap.com/", _TAPTAP_URL)
    async def _parse_moment(self, searched: Match[str]) -> ParseResult:
        moment_id = searched["id"]
        url = f"{_WEB_ORIGIN}/moment/{moment_id}"
        data = await self._fetch("moment/v3/detail", id=moment_id)
        moment = data.get("moment") or {}
        first_post = data.get("first_post") or {}
        if str(moment.get("id_str")) != moment_id:
            raise ContentUnavailableError("TapTap 动态不存在或无法公开访问")

        post_parts = self._rich_parts(
            (first_post.get("contents") or {}).get("json") or []
        )
        contents: list[Content] = []
        for is_text, items in groupby(
            post_parts, key=lambda item: isinstance(item, str)
        ):
            if is_text:
                text = "".join(str(item) for item in items).strip()
                if text:
                    contents.append(TextContent(text))
            else:
                contents.extend(
                    item for item in items if isinstance(item, ImageContent)
                )
        for image in first_post.get("footer_images") or []:
            if source := self._image_source(image.get("original_url")):
                contents.append(ImageContent(source))

        topic = moment.get("topic") or {}
        if video_id := (topic.get("pin_video") or {}).get("video_id"):
            try:
                video_data = await self._fetch(
                    "video-resource/v1/multi-get", video_ids=str(video_id)
                )
            except (ParseException, ClientError, TimeoutError) as exc:
                logger.debug("TapTap video metadata unavailable: %s", exc)
            else:
                for video in video_data.get("list") or []:
                    if video.get("video_id") != video_id:
                        continue
                    source_url = (video.get("play_url") or {}).get("url")
                    if not isinstance(source_url, str) or not is_trusted_https_url(
                        source_url, _MEDIA_DOMAINS
                    ):
                        continue
                    if urlsplit(source_url).path.lower().endswith(".m3u8"):
                        try:
                            playlist = await self._select_media_playlist(source_url)
                        except (ParseException, ClientError, TimeoutError) as exc:
                            logger.debug("TapTap video playlist unavailable: %s", exc)
                            continue
                        source = self.ytdlp.download_hls_video(
                            playlist,
                            video_name=generate_file_name(
                                f"{_WEB_ORIGIN}/video/{video_id}", ".mp4"
                            ),
                        )
                    else:
                        source = self.downloader.download(
                            source_url, default_suffix=".mp4"
                        )
                    contents.append(
                        VideoContent(
                            source,
                            cover=self._image_source(
                                (video.get("raw_cover") or {}).get("url")
                            ),
                            duration=(video.get("info") or {}).get("duration") or 0,
                            format="mp4",
                        )
                    )
                    break

        title = topic.get("title") or ""
        if not (title or contents):
            raise ContentUnavailableError("TapTap 动态未返回正文或可用媒体")
        user = (moment.get("author") or {}).get("user") or {}
        name = user.get("name")
        result = self.result(
            url=url,
            title=title,
            author=Author(name, avatar=self._image_source(user.get("avatar")))
            if name
            else None,
            timestamp=moment.get("created_time"),
            text="\n".join(
                item.text for item in contents if isinstance(item, TextContent)
            ),
            contents=contents,
        )
        if contents:
            if self.cfg.send.render_card:
                items = [item for item in contents if not isinstance(item, TextContent)]
            else:
                items = [TextContent(result.header or title), *contents]
            result.send_groups.append(SendGroup(contents=items))
        return result

    async def _fetch(self, route: str, **params: str) -> dict[str, Any]:
        query = urlencode({**params, "X-UA": _WEB_CLIENT})
        raw, _ = await fetch_public_page(
            self.session,
            f"{_WEB_ORIGIN}/webapiv2/{route}?{query}",
            ("taptap.cn",),
            headers=_WEB_HEADERS,
        )
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise ParseException("TapTap 返回了无效的动态数据") from exc
        if not isinstance(payload, dict) or payload.get("success") is False:
            raise ContentUnavailableError("TapTap 动态或视频资源不可访问")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ContentUnavailableError("TapTap 动态或视频资源不可访问")
        return data

    async def _select_media_playlist(self, url: str) -> str:
        manifest, final_url = await fetch_public_page(
            self.session, url, _MEDIA_DOMAINS, headers=_WEB_HEADERS
        )
        if not manifest.lstrip().startswith("#EXTM3U"):
            raise ParseException("TapTap 返回了无效的视频播放列表")
        lines = [line.strip() for line in manifest.splitlines() if line.strip()]
        variants: list[tuple[int, str]] = []
        for tag, uri in zip(lines, lines[1:]):
            if not tag.startswith("#EXT-X-STREAM-INF:") or uri.startswith("#"):
                continue
            candidate = urljoin(final_url, uri)
            if is_trusted_https_url(candidate, _MEDIA_DOMAINS):
                bandwidth = search(r"[:,]BANDWIDTH=([0-9]+)", tag)
                variants.append((int(bandwidth[1]) if bandwidth else 0, candidate))
        if variants:
            return max(variants, key=lambda variant: variant[0])[1]
        if any(line.startswith("#EXTINF:") for line in lines):
            return final_url
        raise ContentUnavailableError("TapTap 未返回可用的视频分档")

    def _rich_parts(self, parts: list[dict[str, Any]]) -> Iterator[str | ImageContent]:
        for part in parts:
            image = ((part.get("info") or {}).get("img") or {}).get("original_url")
            if source := self._image_source(image):
                yield ImageContent(source)
                if part.get("type") == "tap_emoji":
                    continue
            if text := part.get("text"):
                yield text
            yield from self._rich_parts(part.get("children") or [])
            if part.get("type") == "paragraph":
                yield "\n"

    def _image_source(self, url: object) -> MediaSource | None:
        if isinstance(url, str) and is_trusted_https_url(url, _MEDIA_DOMAINS):
            return self.downloader.download(url, default_suffix=".jpg")
        return None
