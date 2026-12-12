"""Parse Baidu Tieba threads and provide optional account login."""

import json
import re
from typing import ClassVar
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from bs4.element import Comment, NavigableString, Tag

from ...config import PluginConfig
from ...constants import COMMON_HEADER
from ...downloaders import AiohttpDownloader, YtDlpDownloader
from ...exception import (
    ContentUnavailableError,
    LoginRequiredError,
    ParseException,
    VerificationRequiredError,
)
from ...models import (
    Author,
    Content,
    ImageContent,
    ParseResult,
    Platform,
    SendGroup,
    TextContent,
    VideoContent,
)
from ...utils.cookie import CookieJar
from ...utils.url import is_trusted_https_url
from ...utils.webpage import read_page_body
from ..base import BaseParser, handle


class TiebaParser(BaseParser):
    """Fetch a thread's first post with its ordered images and video."""

    platform: ClassVar[Platform] = Platform("tieba", "贴吧")
    MEDIA_DOMAINS = ("baidu.com", "bdimg.com", "bdstatic.com", "bcebos.com")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.cookies = CookieJar(config, config.parser.tieba, "tieba.baidu.com")
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)
        self.ytdlp = YtDlpDownloader(config, proxy=self.proxy)

    @handle(
        "tieba.baidu.com/p/",
        r"(?<![\w.@/-])(?:https?://)?tieba\.baidu\.com/p/(?P<id>\d{1,24})(?![\w])",
    )
    async def _parse_thread(self, searched: re.Match[str]) -> ParseResult:
        thread_id = searched["id"]
        url = f"https://tieba.baidu.com/p/{thread_id}"
        cookies = self.cookies.get(path=f"/p/{thread_id}")
        cookies["TIEBA_NEW_PC"] = "0"
        headers = {
            **COMMON_HEADER,
            "Cookie": "; ".join(f"{key}={value}" for key, value in cookies.items()),
        }
        async with self.session.get(
            url,
            params={"see_lz": "1", "pn": "1"},
            headers=headers,
            allow_redirects=False,
        ) as response:
            if response.status in {404, 410}:
                raise ContentUnavailableError("贴吧帖子不存在或已删除")
            if response.status in {401, 403} or 300 <= response.status < 400:
                raise LoginRequiredError("贴吧帖子需要有效登录态")
            response.raise_for_status()
            body = await read_page_body(response)
            html = body.decode(response.charset or "utf-8", errors="replace")

        if any(
            marker in html.casefold()
            for marker in (
                "百度安全验证",
                "bioc_options",
                "请输入验证码",
                "seccaptcha.baidu.com",
            )
        ):
            raise VerificationRequiredError("贴吧要求在官方页面完成验证")
        if any(
            marker in html
            for marker in (
                "该贴已被删除",
                "该帖已被删除",
                "帖子已被删除",
                "您访问的帖子不存在",
                "本吧暂不开放",
            )
        ):
            raise ContentUnavailableError("贴吧帖子不可访问")
        page = BeautifulSoup(html, "html.parser")
        title = page.select_one("h1.core_title_txt, h3.core_title_txt")
        first = page.select_one(".l_post")
        body = first.select_one(".d_post_content") if first else None
        if first is None or body is None:
            raise ParseException("贴吧页面未返回首帖正文")

        raw = first.get("data-field")
        try:
            data = json.loads(raw) if isinstance(raw, str) else {}
        except ValueError:
            data = {}
        author_data = data.get("author") if isinstance(data, dict) else None
        author = ""
        if isinstance(author_data, dict):
            author = next(
                (
                    str(author_data[key])
                    for key in ("user_name", "user_nickname", "name_show")
                    if author_data.get(key)
                ),
                "",
            )
        if not author and (name := first.select_one(".p_author_name")):
            author = name.get_text(strip=True)

        for node in body.select("script, style, noscript"):
            node.decompose()
        contents: list[Content] = []
        text_parts: list[str] = []
        video_added = False
        media_headers = {"Referer": url}
        for node in body.descendants:
            if isinstance(node, NavigableString) and not isinstance(node, Comment):
                text_parts.append(str(node))
                continue
            if not isinstance(node, Tag):
                continue
            if node.name in {"blockquote", "div", "li", "p", "pre", "section", "br"}:
                text_parts.append("\n")
            if node.name == "img":
                raw_image = (
                    node.get("data-original")
                    or node.get("data-src")
                    or node.get("data-url")
                    or node.get("src")
                )
                media_url = (
                    urljoin(url, raw_image) if isinstance(raw_image, str) else ""
                )
                if not is_trusted_https_url(media_url, self.MEDIA_DOMAINS):
                    continue
                media: Content = ImageContent(
                    self.downloader.download(
                        media_url, default_suffix=".jpg", headers=media_headers
                    )
                )
            elif node.name in {"a", "embed", "source", "video"} and not video_added:
                media_url = ""
                for value in node.attrs.values():
                    if not isinstance(value, str):
                        continue
                    for candidate in re.findall(
                        r"https?://[^\s\"'<>]+", value.replace("\\/", "/")
                    ):
                        candidate = candidate.rstrip(",);]")
                        if is_trusted_https_url(
                            candidate, self.MEDIA_DOMAINS
                        ) and urlsplit(candidate).path.lower().endswith(
                            (".mp4", ".mov", ".m3u8")
                        ):
                            media_url = candidate
                            break
                    if media_url:
                        break
                if not media_url:
                    continue
                source = (
                    self.ytdlp.download(media_url, headers=media_headers)
                    if urlsplit(media_url).path.lower().endswith(".m3u8")
                    else self.downloader.download(
                        media_url, default_suffix=".mp4", headers=media_headers
                    )
                )
                media = VideoContent(source)
                video_added = True
            else:
                continue
            if text := "".join(text_parts).strip():
                contents.append(TextContent(text))
            text_parts.clear()
            contents.append(media)
        if text := "".join(text_parts).strip():
            contents.append(TextContent(text))
        return self.result(
            url=url,
            title=title.get_text(strip=True) if title else f"贴吧帖子 {thread_id}",
            author=Author(author) if author else None,
            text="\n".join(
                item.text for item in contents if isinstance(item, TextContent)
            ),
            contents=contents,
            send_groups=[SendGroup(contents=contents, render_card=False)],
        )
