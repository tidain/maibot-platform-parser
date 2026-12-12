"""Preview public Steam store applications."""

import json
from re import Match
from typing import ClassVar

from bs4 import BeautifulSoup

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader, YtDlpDownloader
from ..exception import ContentUnavailableError
from ..models import (
    Author,
    Content,
    ImageContent,
    ParseResult,
    Platform,
    SendGroup,
    TextContent,
    VideoContent,
)
from ..utils.url import is_trusted_https_url
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle


class SteamParser(BaseParser):
    """Show game metadata, screenshots and the first available trailer."""

    platform: ClassVar[Platform] = Platform("steam", "Steam")
    STORE_HOST = "store.steampowered.com"
    CDN_DOMAINS = ("steamstatic.com", "steamcdn-a.akamaihd.net")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)
        self.ytdlp = YtDlpDownloader(config, proxy=self.proxy)

    @handle(
        "store.steampowered.com/app/",
        r"(?<![\w.@/-])https?://store\.steampowered\.com/app/([1-9]\d{0,9})"
        r"(?:/[\w%.-]+)?/?(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_app(self, searched: Match[str]) -> ParseResult:
        """Fetch public store details and defer screenshot and trailer downloads.

        Args:
            searched: The matched Steam store URL.

        Returns:
            The public store preview and deferred media.
        """
        app_id = searched[1]
        url = f"https://{self.STORE_HOST}/app/{app_id}/"
        payload, _ = await fetch_public_page(
            self.session,
            f"https://{self.STORE_HOST}/api/appdetails/?appids={app_id}&l=schinese&cc=cn",
            (self.STORE_HOST,),
        )
        entry = json.loads(payload).get(app_id) or {}
        app = entry.get("data") or {}
        if not entry.get("success") or str(app.get("steam_appid")) != app_id:
            raise ContentUnavailableError("Steam 商店未公开提供该应用的信息")

        images = dict.fromkeys(
            [
                app.get("header_image"),
                *(shot.get("path_full") for shot in app.get("screenshots", [])[:4]),
            ]
        )
        contents: list[Content] = [
            ImageContent(self.downloader.download(image, default_suffix=".jpg"))
            for image in images
            if isinstance(image, str) and is_trusted_https_url(image, self.CDN_DOMAINS)
        ]
        for movie in app.get("movies") or []:
            mp4 = movie.get("mp4") or {}
            direct = mp4.get("max") or mp4.get("480") or ""
            hls = movie.get("hls_h264") or ""
            if is_trusted_https_url(direct, self.CDN_DOMAINS):
                source = self.downloader.download(direct, default_suffix=".mp4")
            elif is_trusted_https_url(hls, self.CDN_DOMAINS):
                # Steam provides a master playlist with separate video and audio.
                source = self.ytdlp.download_video_relaxed(
                    hls, format="bv*[height<=720]+ba/b[height<=720]/b"
                )
            else:
                continue
            cover_url = movie.get("thumbnail") or ""
            contents.append(
                VideoContent(
                    source,
                    title=movie.get("name") or "",
                    cover=self.downloader.download(cover_url, default_suffix=".jpg")
                    if is_trusted_https_url(cover_url, self.CDN_DOMAINS)
                    else None,
                )
            )
            break

        description = BeautifulSoup(
            app.get("short_description") or "", "html.parser"
        ).get_text(" ", strip=True)
        release = (app.get("release_date") or {}).get("date")
        price = (
            "免费"
            if app.get("is_free")
            else (app.get("price_overview") or {}).get("final_formatted")
        )
        details = [
            description,
            f"发行日期 {release}" if release else "",
            f"价格 {price}" if price else "",
        ]
        developers = "、".join(app.get("developers") or [])
        result = self.result(
            url=url,
            title=app["name"],
            author=Author(developers) if developers else None,
            text="\n".join(filter(None, details)),
            contents=contents,
        )
        if contents and not self.cfg.send.render_card:
            summary = "\n".join(part for part in (result.header, result.text) if part)
            result.send_groups = [SendGroup(contents=[TextContent(summary), *contents])]
        return result
