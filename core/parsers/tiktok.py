import re
from html import unescape
from typing import ClassVar

from ..config import PluginConfig
from ..cookie import CookieJar
from ..data import Author, ImageContent, Platform, VideoContent
from ..download import Downloader
from ..exception import ParseException
from .base import BaseParser, handle


class TikTokParser(BaseParser):
    # 平台信息
    platform: ClassVar[Platform] = Platform(name="tiktok", display_name="TikTok")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.headers.update(
            {"Origin": "https://www.tiktok.com", "Referer": "https://www.tiktok.com/"}
        )
        self.mycfg = config.parser.tiktok
        self.cookiejar = CookieJar(config, self.mycfg, "tiktok.com")

    @handle("tiktok.com", r"(www|vt|vm|m)\.tiktok\.com/[A-Za-z0-9._?%&+\-=/#@]*")
    async def _parse(self, searched: re.Match[str]):
        # 从匹配对象中获取原始URL
        url, prefix = searched.group(0), searched.group(1)

        if not url.startswith("http"):
            url = f"https://{url}"

        # vt/vm 短链与 /t/ 分享短链都需要先还原为最终长链接
        if prefix in ("vt", "vm") or "/t/" in url:
            url = await self.get_redirect_url(url, headers=self.headers)

        # 图文作品走图文解析
        if "/photo/" in url:
            photo_result = await self._parse_photo(url)
            if photo_result is not None:
                return photo_result
            raise ParseException(
                "该 TikTok 链接是图文作品，需要额外开启 tiktok_confirm_thirdparty 才能解析"
            )

        # 获取视频信息
        video_info = await self.downloader.ytdlp_extract_info(
            url, headers=self.headers, proxy=self.proxy
        )

        # 下载封面和视频
        cover = self.downloader.download_img(
            url=video_info.thumbnail, headers=self.headers, proxy=self.proxy
        )
        video = self.downloader.ytdlp_download_video(
            url,
            cookiefile=self.cookiejar.cookie_file,
            headers=self.headers,
            proxy=self.proxy,
            format="best",
        )

        return self.result(
            title=video_info.title,
            author=Author(name=video_info.channel),
            contents=[VideoContent(video, cover, duration=video_info.duration)],
            timestamp=video_info.timestamp,
            url=url,
        )

    async def _parse_photo(self, url: str):
        """通过 TikWM 第三方接口解析 TikTok 图文作品，未开启第三方确认时返回 None。"""
        if not getattr(self.mycfg, "use_tikwm", False):
            return None
        try:
            async with self.session.get(
                "https://www.tikwm.com/api/",
                params={"url": url},
                headers=self.headers,
                proxy=self.proxy,
            ) as resp:
                if resp.status != 200:
                    return None
                payload = await resp.json()
        except Exception:
            return None

        if not isinstance(payload, dict) or payload.get("code") != 0:
            return None
        data = payload.get("data")
        if not isinstance(data, dict):
            return None
        images = data.get("images")
        if not images:
            return None

        author = data.get("author") or {}
        author_name = (
            author.get("nickname") or author.get("unique_id") or "TikTok User"
            if isinstance(author, dict)
            else "TikTok User"
        )
        contents = [
            ImageContent(
                self.downloader.download_img(
                    url=image_url, headers=self.headers, proxy=self.proxy
                )
            )
            for image_url in images
            if isinstance(image_url, str)
        ]
        if not contents:
            return None

        return self.result(
            title=unescape(str(data.get("title") or "TikTok 图文")).strip(),
            author=Author(name=author_name),
            contents=contents,
            timestamp=data.get("create_time") or None,
            url=url,
        )
