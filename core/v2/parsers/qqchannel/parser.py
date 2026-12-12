"""Read public QQ Channel posts from cards and canonical post links."""

import json
import secrets
from collections.abc import Mapping
from re import Match
from typing import ClassVar

from aiohttp import ClientError

from ...config import PluginConfig
from ...constants import COMMON_HEADER
from ...downloaders import AiohttpDownloader
from ...exception import ContentUnavailableError, ParseException
from ...models import (
    AudioContent,
    Author,
    Content,
    ImageContent,
    ParseResult,
    Platform,
    SendGroup,
    TextContent,
    VideoContent,
)
from ...utils.share import QQChannelCard
from ...utils.url import is_trusted_https_url
from ...utils.webpage import read_page_body
from ..base import BaseParser, handle
from .content import IMAGE_HOST_SUFFIXES, parse_feed


class QQChannelParser(BaseParser):
    """Expand QQ Channel cards and post links into public feed details."""

    platform: ClassVar[Platform] = Platform("qqchannel", "腾讯频道")
    DETAIL_URL = (
        "https://pd.qq.com/qunng/guild/gotrpc/noauth/"
        "trpc.qchannel.commreader.ComReader/GetFeedDetail?bkn&_v=1.0.1"
    )

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    @handle(
        "pd.qq.com/g/",
        r"(?<![\w.@/-])https://pd\.qq\.com/g/(?P<channel>[A-Za-z0-9_-]{1,128})"
        r"/post/(?P<feed_id>B_[A-Za-z0-9_-]{1,190})(?![\w/-])",
    )
    async def _parse_post_link(self, searched: Match[str]) -> ParseResult:
        return await self.parse_card(
            QQChannelCard(url=searched[0], feed_id=searched["feed_id"]),
            require_detail=True,
        )

    async def parse_card(
        self, card: QQChannelCard, *, require_detail: bool = False
    ) -> ParseResult:
        """Resolve the public feed details or return the share preview.

        Args:
            card: Validated public fields from the original card.
            require_detail: Whether the input needs live detail to be useful.

        Returns:
            Ordered post contents, or a title and cover when details are unavailable.

        Raises:
            ContentUnavailableError: A direct post link returned no public detail.
        """
        title = card.title or "腾讯频道帖子"
        feed_title = ""
        author = ""
        contents: list[Content] = []
        media_headers = {"Referer": card.url, "User-Agent": COMMON_HEADER["User-Agent"]}
        if card.feed_id:
            guest = str(144115351284613120 + secrets.randbelow(12_884_901_888))
            headers = {
                **media_headers,
                "Cookie": f"uuid={guest}; p_uin={guest}",
                "X-Oidb": '{"uint32_command":"0x10f4","uint32_service_type":14}',
                "X-QQ-Client-AppId": "537246381",
            }
            request = {
                "feedId": card.feed_id,
                "from": 2,
                "detail_type": 1,
                "content_type": 2,
                "channelSign": {},
                "extInfo": {
                    "mapInfo": [
                        {"key": "qc-tabid", "value": "ark"},
                        {"key": "qc-pageid", "value": "pc"},
                    ]
                },
            }
            try:
                async with self.session.post(
                    self.DETAIL_URL,
                    json=request,
                    headers=headers,
                    allow_redirects=False,
                ) as response:
                    response.raise_for_status()
                    body = await read_page_body(response)
                payload = json.loads(body)
                data = (
                    payload.get("data")
                    if isinstance(payload, dict) and payload.get("retcode") == 0
                    else None
                )
                feed = data.get("feed") if isinstance(data, Mapping) else None
                if isinstance(feed, Mapping):
                    feed_title, author, blocks = parse_feed(feed)
                    title = feed_title or title
                    for item in blocks:
                        if item.kind == "text":
                            contents.append(TextContent(item.value))
                        elif item.kind == "image":
                            contents.append(
                                ImageContent(
                                    self.downloader.download(
                                        item.value,
                                        default_suffix=".jpg",
                                        headers=media_headers,
                                    )
                                )
                            )
                        elif item.kind == "video":
                            contents.append(
                                VideoContent(
                                    self.downloader.download(
                                        item.value,
                                        default_suffix=".mp4",
                                        headers=media_headers,
                                    )
                                )
                            )
                        elif item.kind == "audio":
                            contents.append(
                                AudioContent(
                                    self.downloader.download(
                                        item.value,
                                        default_suffix=".mp3",
                                        headers=media_headers,
                                    )
                                )
                            )
            except (
                ClientError,
                TimeoutError,
                ParseException,
                ValueError,
                RecursionError,
            ):
                pass
        if require_detail and not (feed_title or contents):
            raise ContentUnavailableError("腾讯频道未返回公开帖子详情")
        if not contents and is_trusted_https_url(card.cover, IMAGE_HOST_SUFFIXES):
            contents.append(
                ImageContent(
                    self.downloader.download(
                        card.cover, default_suffix=".jpg", headers=media_headers
                    )
                )
            )
        return self.result(
            url=card.url,
            title=title,
            author=Author(author) if author else None,
            text="\n".join(
                item.text for item in contents if isinstance(item, TextContent)
            ),
            contents=contents,
            send_groups=[
                SendGroup(contents=[TextContent(title), *contents], render_card=False)
            ],
        )
