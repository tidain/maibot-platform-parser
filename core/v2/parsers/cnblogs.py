"""Parse public CNBlogs articles."""

from datetime import datetime
from re import Match, fullmatch
from typing import ClassVar
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError
from ..models import Author, ParseResult, Platform, SendGroup, TextContent
from ..utils.article import article_contents
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle


class CNBlogsParser(BaseParser):
    """Read the public article body on CNBlogs."""

    platform: ClassVar[Platform] = Platform("cnblogs", "博客园")
    ARTICLE_PATH = r"/(?P<blog>[\w-]+)/p/(?P<id>[1-9]\d{0,18})(?:\.html)?/?"

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    @handle(
        "cnblogs.com/",
        rf"(?<![\w.@/-])https?://(?:www\.)?cnblogs\.com{ARTICLE_PATH}(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_article(self, searched: Match[str]) -> ParseResult:
        """Extract the main article while retaining code and inline images.

        Args:
            searched: The matched CNBlogs article URL.

        Returns:
            The article and its text and images in reading order.
        """
        blog, article_id = searched.group("blog", "id")
        url = f"https://www.cnblogs.com/{blog}/p/{article_id}.html"
        html, final_url = await fetch_public_page(self.session, url, ("cnblogs.com",))
        final = urlsplit(final_url)
        route = fullmatch(self.ARTICLE_PATH, final.path)
        if (
            final.hostname not in {"cnblogs.com", "www.cnblogs.com"}
            or route is None
            or route["blog"].casefold() != blog.casefold()
            or route["id"] != article_id
        ):
            raise ContentUnavailableError("博客园链接未指向同一篇文章")
        page = BeautifulSoup(html, "html.parser")
        body = page.select_one("#cnblogs_post_body")
        heading = page.select_one("#cb_post_title_url")
        if body is None or heading is None:
            raise ContentUnavailableError("博客园文章正文不可访问")
        title = heading.get_text(strip=True)
        author_node = page.select_one("#post_detail .postDesc a")
        author = author_node.get_text(strip=True) if author_node else blog
        published = page.select_one("meta[property='article:published_time']")
        timestamp = None
        if published is not None and isinstance(value := published.get("content"), str):
            try:
                date = datetime.fromisoformat(value)
                if date.tzinfo is not None:
                    timestamp = int(date.timestamp())
            except ValueError:
                pass
        contents = article_contents(
            body, final_url, ("cnblogs.com", "cnblogsimg.com"), self.downloader
        )
        if not contents:
            raise ContentUnavailableError("博客园文章正文为空")
        return self.result(
            url=final_url,
            title=title,
            author=Author(author),
            timestamp=timestamp,
            text="\n".join(
                item.text for item in contents if isinstance(item, TextContent)
            ),
            contents=contents,
            send_groups=[
                SendGroup(contents=[TextContent(title), *contents], render_card=False)
            ],
        )
