"""Parse public X posts through FxTwitter."""

from contextlib import suppress
from datetime import datetime
from re import Match
from typing import Any, ClassVar
from urllib.parse import urlsplit

from aiohttp import ClientError

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ParseException
from ..models import (
    Author,
    Content,
    DynamicContent,
    ImageContent,
    ParseResult,
    Platform,
    VideoContent,
)
from ..utils.url import is_trusted_https_url
from .base import BaseParser, handle

_FXTWITTER_STATUS_URL = "https://api.fxtwitter.com/2/status"
_MEDIA_DOMAINS = ("twimg.com",)
_POST_DOMAINS = ("x.com", "twitter.com")


def _trusted_media_url(value: object) -> str | None:
    if isinstance(value, str) and is_trusted_https_url(value, _MEDIA_DOMAINS):
        return value
    return None


class XParser(BaseParser):
    """Parse X posts and their quoted posts."""

    platform: ClassVar[Platform] = Platform(name="x", display_name="X")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    @handle(
        "twitter.com",
        (
            r"(?<![A-Za-z0-9.-])(?:(?:www|mobile)\.)?twitter\.com/"
            r"(?:[A-Za-z0-9_]+/)*status/(?P<id>[0-9]+)"
        ),
    )
    @handle(
        "x.com",
        (
            r"(?<![A-Za-z0-9.-])(?:www\.)?x\.com/"
            r"(?:[A-Za-z0-9_]+/)*status/(?P<id>[0-9]+)"
        ),
    )
    async def _parse(self, searched: Match[str]) -> ParseResult:
        post_id = searched["id"]
        try:
            async with self.session.get(
                f"{_FXTWITTER_STATUS_URL}/{post_id}",
                headers={"Accept": "application/json"},
                allow_redirects=False,
            ) as response:
                code = response.status
                payload = await response.json() if code == 200 else None
        except (ClientError, TimeoutError) as exc:
            raise ParseException("FxTwitter 请求失败") from exc
        except ValueError as exc:
            raise ParseException("FxTwitter 返回了无效的 JSON") from exc

        if isinstance(payload, dict):
            code = payload.get("code", code)
        if code == 429:
            raise ParseException("FxTwitter 接口限流，请稍后重试")
        if code in (401, 403, 404):
            raise ParseException("帖子不存在或不可见")
        if code != 200:
            raise ParseException(f"FxTwitter 请求失败（状态码 {code}）")

        match payload:
            case {"status": {"type": "status", "id": status_id} as post} if (
                status_id == post_id
            ):
                result = self._build_post(post, f"https://{searched[0]}")
            case {"status": {"type": "tombstone"}}:
                raise ParseException("帖子不存在或不可见")
            case _:
                raise ParseException("FxTwitter 返回了无效的帖子数据")
        if not (result.text or result.contents or result.repost):
            raise ParseException("帖子没有可解析的内容")
        return self._with_chat_text(result)

    def _build_post(self, post: dict[str, Any], url: str) -> ParseResult:
        author = None
        if isinstance(user := post.get("author"), dict):
            avatar = _trusted_media_url(user.get("avatar_url"))
            author = Author(
                user.get("name") or user.get("screen_name") or "无用户名",
                avatar=self.downloader.download(avatar, default_suffix=".jpg")
                if avatar
                else None,
            )

        timestamp = post.get("created_timestamp")
        if type(timestamp) is not int:
            timestamp = None
            if isinstance(created_at := post.get("created_at"), str):
                with suppress(ValueError):
                    timestamp = int(
                        datetime.strptime(
                            created_at, "%a %b %d %H:%M:%S %z %Y"
                        ).timestamp()
                    )

        repost = None
        match post.get("quote"):
            case {"type": "status", "id": str(quote_id)} as quote if (
                quote_id.isdecimal()
            ):
                quote_url = quote.get("url")
                if not (
                    isinstance(quote_url, str)
                    and is_trusted_https_url(quote_url, _POST_DOMAINS)
                ):
                    quote_url = f"https://x.com/i/web/status/{quote_id}"
                repost = self._build_post(quote, quote_url)

        text = post.get("text")
        return self.result(
            text=text.strip() if isinstance(text, str) else "",
            author=author,
            timestamp=timestamp,
            url=url,
            contents=self._parse_media(post.get("media")),
            repost=repost,
        )

    def _parse_media(self, media: object) -> list[Content]:
        if not isinstance(media, dict) or not isinstance(
            entries := media.get("all"), list
        ):
            return []

        contents: list[Content] = []
        for entry in entries:
            match entry:
                case {"type": "photo", "url": photo_url}:
                    if url := _trusted_media_url(photo_url):
                        contents.append(
                            ImageContent(
                                self.downloader.download(url, default_suffix=".jpg"),
                                alt=entry.get("altText") or "",
                            )
                        )
                case {"type": "video" | "gif" as kind}:
                    if not (url := self._pick_video_url(entry)):
                        continue
                    source = self.downloader.download(url, default_suffix=".mp4")
                    thumbnail = _trusted_media_url(entry.get("thumbnail_url"))
                    preview = None
                    if thumbnail:
                        preview = ImageContent(
                            self.downloader.download(thumbnail, default_suffix=".jpg")
                        )
                    if kind == "gif":
                        contents.append(DynamicContent(source, preview=preview))
                    else:
                        duration = entry.get("duration")
                        contents.append(
                            VideoContent(
                                source,
                                cover=preview,
                                duration=duration
                                if isinstance(duration, (float, int))
                                else 0.0,
                                format="mp4",
                            )
                        )
        return contents

    @staticmethod
    def _pick_video_url(video: dict[str, Any]) -> str | None:
        best_url = None
        best_bitrate = -1
        if isinstance(formats := video.get("formats"), list):
            for variant in formats:
                if not isinstance(variant, dict):
                    continue
                if not (url := _trusted_media_url(variant.get("url"))):
                    continue
                container = variant.get("container")
                if container != "mp4" and (
                    container or not urlsplit(url).path.lower().endswith(".mp4")
                ):
                    continue
                bitrate = variant.get("bitrate")
                bitrate = bitrate if isinstance(bitrate, (float, int)) else 0
                if bitrate > best_bitrate:
                    best_url, best_bitrate = url, bitrate

        if best_url is not None:
            return best_url
        for key in ("url", "transcode_url"):
            url = _trusted_media_url(video.get(key))
            if url and urlsplit(url).path.lower().endswith(".mp4"):
                return url
        return None
