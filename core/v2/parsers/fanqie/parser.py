"""Preview public novel share links."""

import re
from typing import ClassVar
from urllib.parse import parse_qs, urljoin, urlsplit

from ...config import PluginConfig
from ...constants import COMMON_HEADER
from ...downloaders import AiohttpDownloader
from ...exception import ContentUnavailableError, ParseException
from ...models import Author, ImageContent, ParseResult, Platform
from ...utils.url import is_trusted_https_url
from ...utils.webpage import fetch_public_page
from ..base import BaseParser, handle
from .content import extract_metadata


class FanqieParser(BaseParser):
    """Resolve a public Fanqie share and extract its book metadata."""

    platform: ClassVar[Platform] = Platform("fanqie", "番茄小说")
    PAGE_DOMAINS = ("changdunovel.com", "fanqienovel.com")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    @handle(
        "changdunovel.com/t/",
        r"(?<![\w.@/-])https://(?:[\w-]+\.)?changdunovel\.com/t/[A-Za-z0-9_-]{1,128}/?(?:\?[^\s<>\"'，。！？]*)?",
    )
    @handle(
        "fanqienovel.com/page/",
        r"(?<![\w.@/-])https://(?:[\w-]+\.)?fanqienovel\.com/page/\d{1,32}/?(?![\w])",
    )
    async def _parse_book(self, searched: re.Match[str]) -> ParseResult:
        current = searched.group(0)
        book_id = ""
        for _ in range(6):
            if not is_trusted_https_url(current, self.PAGE_DOMAINS):
                raise ContentUnavailableError("番茄小说分享链接跳转到不支持的地址")
            parsed = urlsplit(current)
            if parsed.hostname and parsed.hostname.endswith("fanqienovel.com"):
                if detail := re.fullmatch(r"/page/(\d{1,32})/?", parsed.path):
                    book_id = detail[1]
                    break
            elif ids := parse_qs(parsed.query).get("book_id"):
                if len(ids) == 1 and re.fullmatch(r"\d{1,32}", ids[0]):
                    book_id = ids[0]
                    break
            async with self.session.get(
                current, headers=COMMON_HEADER, allow_redirects=False
            ) as response:
                location = response.headers.get("Location")
                if response.status not in {301, 302, 303, 307, 308} or not location:
                    raise ContentUnavailableError("番茄小说分享链接未指向作品")
                current = urljoin(current, location)
        if not book_id:
            raise ParseException("番茄小说分享链接跳转次数过多")
        url = f"https://fanqienovel.com/page/{book_id}"
        html, final_url = await fetch_public_page(
            self.session, url, ("fanqienovel.com",), headers=COMMON_HEADER
        )
        if urlsplit(final_url).path.rstrip("/") != f"/page/{book_id}":
            raise ContentUnavailableError("番茄小说分享链接未指向原作品")
        book = extract_metadata(html, final_url, expected_book_id=book_id)
        if not book.title:
            raise ContentUnavailableError("番茄小说未返回作品信息")
        return self.result(
            url=final_url,
            title=book.title,
            author=Author(book.author) if book.author else None,
            text=book.description,
            contents=[
                ImageContent(
                    self.downloader.download(book.cover_url, default_suffix=".jpg")
                )
            ]
            if is_trusted_https_url(book.cover_url, (*self.PAGE_DOMAINS, "byteimg.com"))
            else [],
        )
