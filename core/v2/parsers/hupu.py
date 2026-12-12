"""Parse the main post of a public Hupu thread."""

import json
from html import unescape
from re import Match, fullmatch
from typing import ClassVar
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader, YtDlpDownloader
from ..exception import ContentUnavailableError
from ..models import Author, ParseResult, Platform, SendGroup, TextContent, VideoContent
from ..utils.article import article_contents
from ..utils.media_files import generate_file_name
from ..utils.url import is_trusted_https_url
from ..utils.webpage import MOBILE_PAGE_HEADERS, fetch_public_page
from .base import BaseParser, handle


class HupuParser(BaseParser):
    """Read the main post from the public thread page state."""

    platform: ClassVar[Platform] = Platform("hupu", "虎扑")
    THREAD_ID = r"(?P<id>[1-9]\d{0,19})(?:_\d+)?(?:\.html)?"
    MEDIA_DOMAINS = ("hupu.com", "hoopchina.com.cn")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)
        self.ytdlp = YtDlpDownloader(config, proxy=self.proxy)

    @handle(
        "hupu.com/",
        rf"(?<![\w.@/-])https?://(?:bbs\.hupu\.com/|m\.hupu\.com/bbs(?:-share)?/){THREAD_ID}"
        r"(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_thread(self, searched: Match[str]) -> ParseResult:
        """Extract the public main post, images and direct video attachments.

        Args:
            searched: The matched desktop or mobile Hupu thread URL.

        Returns:
            The public main post and deferred media.
        """
        thread_id = searched["id"]
        url = f"https://bbs.hupu.com/{thread_id}.html"
        html, final_url = await fetch_public_page(
            self.session,
            f"https://m.hupu.com/bbs/{thread_id}.html",
            ("bbs.hupu.com", "m.hupu.com"),
            headers=MOBILE_PAGE_HEADERS,
        )
        final = urlsplit(final_url)
        route = fullmatch(rf"/(?:bbs/)?{self.THREAD_ID}", final.path)
        if route is None or route["id"] != thread_id:
            raise ContentUnavailableError("虎扑链接未指向同一个主帖")
        state = BeautifulSoup(html, "html.parser").select_one("script#__NEXT_DATA__")
        if state is None or not state.string:
            raise ContentUnavailableError("虎扑主帖正文不可访问")
        props = json.loads(state.string).get("props") or {}
        page_props = props.get("pageProps") or {}
        thread = (page_props.get("detail") or {}).get("thread") or {}
        mobile_video = {}
        if not thread:
            mobile = (page_props.get("threadData") or {}).get("data") or {}
            info = page_props.get("threadInfo") or {}
            basic = mobile.get("basicInfo") or {}
            thread = (info.get("t_detail") or {}).copy()
            if not basic or str(thread.get("tid")) != str(basic.get("tid")):
                raise ContentUnavailableError("虎扑主帖标识不一致")
            thread["status"] = basic.get("status")
            thread["visibleRange"] = mobile.get("visibleRange")
            thread["author"] = {"puname": (info.get("t_author") or {}).get("username")}
            mobile_video = mobile.get("video_info") or {}
        if (
            str(thread.get("tid")) != thread_id
            or str(thread.get("status", 0)) != "0"
            or thread.get("visibleRange") not in (None, "", "ALL_SEE")
            or any(
                thread.get(key) in (True, 1, "1", "true")
                for key in (
                    "isAudit",
                    "isHidden",
                    "isDelete",
                    "isSelfDelete",
                    "hidePost",
                )
            )
        ):
            raise ContentUnavailableError("虎扑主帖不存在或无法公开访问")
        body = BeautifulSoup(thread.get("content") or "", "html.parser")
        contents = article_contents(body, url, self.MEDIA_DOMAINS, self.downloader)
        videos = [
            (thread.get("video"), thread.get("videoCover")),
            (mobile_video.get("url"), mobile_video.get("cover"))
            if isinstance(mobile_video, dict)
            else (None, None),
        ]
        videos.extend(
            (
                tag.get("src")
                or tag.get("data-src")
                or (source.get("src") if (source := tag.find("source")) else None),
                tag.get("poster"),
            )
            for tag in body.find_all("video")
        )
        seen: set[str] = set()
        for source, poster in videos:
            if not isinstance(source, str) or not source:
                continue
            video_url = urljoin(url, source)
            if video_url.startswith("http://"):
                video_url = "https://" + video_url.removeprefix("http://")
            if video_url in seen or not is_trusted_https_url(
                video_url, self.MEDIA_DOMAINS
            ):
                continue
            video_path = urlsplit(video_url).path.lower()
            if video_path.endswith(".m3u8"):
                video = self.ytdlp.download_hls_video(
                    video_url, video_name=generate_file_name(video_url, ".mp4")
                )
            elif video_path.endswith(".mp4"):
                video = self.downloader.download(
                    video_url, default_suffix=".mp4", headers={"Referer": url}
                )
            else:
                continue
            seen.add(video_url)
            cover = urljoin(url, poster) if isinstance(poster, str) else ""
            contents.append(
                VideoContent(
                    video,
                    cover=self.downloader.download(
                        cover, default_suffix=".jpg", headers={"Referer": url}
                    )
                    if is_trusted_https_url(cover, self.MEDIA_DOMAINS)
                    else None,
                )
            )

        if not contents:
            raise ContentUnavailableError("虎扑主帖未返回正文或可用媒体")
        title = unescape(thread.get("title") or "")
        author = (thread.get("author") or {}).get("puname")
        created = str(thread.get("createdAt") or "")
        return self.result(
            url=url,
            title=title,
            author=Author(author) if author else None,
            timestamp=(
                int(created) // (1000 if len(created) > 10 else 1)
                if created.isdecimal()
                else None
            ),
            text="\n".join(
                item.text for item in contents if isinstance(item, TextContent)
            ),
            contents=contents,
            send_groups=[
                SendGroup(
                    contents=[TextContent(title), *contents] if title else contents,
                    render_card=False,
                )
            ],
        )
