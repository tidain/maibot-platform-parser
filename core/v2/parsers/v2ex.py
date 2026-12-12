"""Parse the main post of a public V2EX topic."""

import json
from html import escape
from re import Match
from typing import ClassVar

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError
from ..models import Author, ParseResult, Platform, SendGroup, TextContent
from ..utils.article import article_contents
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle


class V2EXParser(BaseParser):
    """Read publicly visible topics through the V2EX topics API."""

    platform: ClassVar[Platform] = Platform("v2ex", "V2EX")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    @handle(
        "v2ex.com/t/",
        r"(?<![\w.@/-])https?://(?:www\.)?v2ex\.com/t/([1-9]\d{0,18})/?"
        r"(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_topic(self, searched: Match[str]) -> ParseResult:
        """Fetch the topic and preserve the order of its text and images.

        Args:
            searched: The matched V2EX topic URL.

        Returns:
            The initial topic post and its metadata.
        """
        topic_id = searched[1]
        url = f"https://www.v2ex.com/t/{topic_id}"
        raw, _ = await fetch_public_page(
            self.session,
            f"https://www.v2ex.com/api/topics/show.json?id={topic_id}",
            ("v2ex.com",),
        )
        payload = json.loads(raw)
        topic = payload[0] if isinstance(payload, list) and payload else {}
        if str(topic.get("id")) != topic_id or not (title := topic.get("title")):
            raise ContentUnavailableError("V2EX 主题不存在或无法公开访问")
        body = topic.get("content_rendered") or escape(
            topic.get("content") or ""
        ).replace("\n", "<br>")
        contents = article_contents(
            body, url, ("v2ex.co", "v2ex.com", "imgur.com"), self.downloader
        )
        author = (topic.get("member") or {}).get("username")
        return self.result(
            url=url,
            title=title,
            author=Author(author) if author else None,
            timestamp=topic.get("created"),
            text="\n".join(
                item.text for item in contents if isinstance(item, TextContent)
            ),
            contents=contents,
            send_groups=[
                SendGroup(contents=[TextContent(title), *contents], render_card=False)
            ],
        )
