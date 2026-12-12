"""Parse public Weishi shares."""

import json
from re import Match, fullmatch, search
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError
from ..models import Author, ParseResult, Platform, VideoContent
from ..utils.url import is_trusted_https_url
from ..utils.webpage import MOBILE_PAGE_HEADERS, fetch_public_page
from .base import BaseParser, handle


class WeishiParser(BaseParser):
    """Read the video published in a Weishi share page."""

    platform: ClassVar[Platform] = Platform("weishi", "微视")
    FEED_ID = r"[A-Za-z0-9_-]{1,64}"
    SHARE_PATH = "/ws/app-pages/share/index.html"
    SHARE_FIELDS = r"[^\s#<>\])，。！？]+"

    def __init__(self, config: PluginConfig) -> None:
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    @handle(
        "weishi.qq.com/",
        r"(?<![\w.@/-])https?://(?:video\.weishi\.qq\.com/(?P<short>[A-Za-z0-9]{3,32})/?"
        rf"|isee\.weishi\.qq\.com/ws/app-pages/share/index\.html\?(?P<query>{SHARE_FIELDS}))"
        r"(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_share(self, searched: Match[str]) -> ParseResult:
        """Resolve a share link and load playback metadata from its landing page.

        Args:
            searched: A short link or a share page link.

        Returns:
            Video metadata with lazy playback, cover, and avatar sources.

        Raises:
            ContentUnavailableError: The share lacks a matching public video.
        """
        expected_id = None
        if short := searched["short"]:
            url = f"https://video.weishi.qq.com/{short}"
        else:
            expected_id = parse_qs(searched["query"]).get("id", [""])[0]
            if not fullmatch(self.FEED_ID, expected_id):
                raise ContentUnavailableError("微视链接缺少有效的作品 ID")
            url = f"https://isee.weishi.qq.com{self.SHARE_PATH}?id={expected_id}"
        html, final_url = await fetch_public_page(
            self.session,
            url,
            ("video.weishi.qq.com", "isee.weishi.qq.com"),
            headers=MOBILE_PAGE_HEADERS,
        )
        final = urlsplit(final_url)
        feed_id = parse_qs(final.query).get("id", [""])[0]
        if (
            final.hostname != "isee.weishi.qq.com"
            or final.path != self.SHARE_PATH
            or not fullmatch(self.FEED_ID, feed_id)
            or (expected_id and feed_id != expected_id)
        ):
            raise ContentUnavailableError("微视链接未指向可解析的公开作品")

        feed = None
        for script in BeautifulSoup(html, "html.parser").find_all("script"):
            body = script.string or ""
            marker = search(r"\bwindow\.Vise\.initState\s*=\s*", body)
            if marker is None:
                continue
            try:
                data, _ = json.JSONDecoder().raw_decode(body, marker.end())
            except (ValueError, RecursionError):
                continue
            if isinstance(data, dict):
                feed = next(
                    (
                        item
                        for item in data.get("feedsList") or []
                        if isinstance(item, dict) and item.get("id") == feed_id
                    ),
                    None,
                )
                if feed is not None:
                    break
        if feed is None:
            raise ContentUnavailableError("微视未返回对应的公开作品")

        poster = feed.get("poster") or {}
        media = {}
        for kind, value, domains in (
            ("video", feed.get("videoUrl"), ("weishi.qq.com",)),
            ("cover", feed.get("videoCover"), ("weishi.qq.com", "qpic.cn")),
            ("avatar", poster.get("avatar"), ("weishi.qq.com", "qlogo.cn", "qpic.cn")),
        ):
            if not isinstance(value, str):
                continue
            if value.startswith("http://"):
                value = "https://" + value.removeprefix("http://")
            if is_trusted_https_url(value, domains):
                media[kind] = value
        if "video" not in media:
            raise ContentUnavailableError("微视未提供公开播放地址")

        title = feed.get("feedDesc") or feed.get("materialDesc") or "微视视频"
        canonical = f"https://isee.weishi.qq.com{self.SHARE_PATH}?id={feed_id}"
        headers = MOBILE_PAGE_HEADERS | {"Referer": canonical}
        video = feed.get("video") or {}
        return self.result(
            url=canonical,
            title=title,
            author=Author(
                poster["nick"],
                avatar=self.downloader.download(
                    media["avatar"], default_suffix=".jpg", headers=headers
                )
                if "avatar" in media
                else None,
            )
            if poster.get("nick")
            else None,
            timestamp=feed.get("createTime") or None,
            contents=[
                VideoContent(
                    self.downloader.download(
                        media["video"], default_suffix=".mp4", headers=headers
                    ),
                    cover=self.downloader.download(
                        media["cover"], default_suffix=".jpg", headers=headers
                    )
                    if "cover" in media
                    else None,
                    title=title,
                    duration=(video.get("duration") or 0) / 1000,
                    format="mp4",
                )
            ],
        )
