"""Parse the publicly visible body of CSDN blog articles."""

from re import Match, fullmatch
from typing import ClassVar
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError
from ..models import Author, ParseResult, Platform, SendGroup, TextContent
from ..utils.article import article_contents
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle


class CSDNParser(BaseParser):
    """Read public CSDN blog content."""

    platform: ClassVar[Platform] = Platform("csdn", "CSDN")
    ARTICLE_PATH = r"/(?P<account>[\w-]+)/article/details/(?P<id>[1-9]\d{0,18})/?"

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    @handle(
        "blog.csdn.net/",
        rf"(?<![\w.@/-])https?://blog\.csdn\.net{ARTICLE_PATH}(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_article(self, searched: Match[str]) -> ParseResult:
        """Read the article body and exclude page controls from the preview.

        Args:
            searched: The matched CSDN article URL.

        Returns:
            The article and its text and images in reading order.
        """
        account, article_id = searched.group("account", "id")
        url = f"https://blog.csdn.net/{account}/article/details/{article_id}"
        html, final_url = await fetch_public_page(self.session, url, ("blog.csdn.net",))
        page = BeautifulSoup(html, "html.parser")
        canonical = page.select_one("link[rel=canonical]")
        href = canonical.get("href") if canonical else None
        for candidate in (
            final_url,
            urljoin(final_url, href) if isinstance(href, str) else final_url,
        ):
            parsed = urlsplit(candidate)
            route = fullmatch(self.ARTICLE_PATH, parsed.path)
            if (
                parsed.hostname != "blog.csdn.net"
                or route is None
                or route["id"] != article_id
            ):
                raise ContentUnavailableError("CSDN 链接未指向同一篇文章")
        heading = page.select_one("#articleContentId")
        body = page.select_one("#content_views")
        if heading is None or body is None:
            raise ContentUnavailableError("CSDN 文章正文不可访问")
        for node in body.select(
            ".hljs-button, .code-toolbar > .toolbar, .hide-article-box, .recommend-box"
        ):
            node.decompose()
        contents = article_contents(body, final_url, ("csdnimg.cn",), self.downloader)
        if not contents:
            raise ContentUnavailableError("CSDN 文章正文为空")
        title = heading.get_text(strip=True)
        author_node = page.select_one(".article-info-box .follow-nickName")
        author = author_node.get_text(strip=True) if author_node else account
        return self.result(
            url=final_url,
            title=title,
            author=Author(author),
            text="\n".join(
                item.text for item in contents if isinstance(item, TextContent)
            ),
            contents=contents,
            send_groups=[
                SendGroup(contents=[TextContent(title), *contents], render_card=False)
            ],
        )
