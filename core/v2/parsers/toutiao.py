"""Parse public Toutiao articles, posts and videos."""

import base64
import json
from binascii import Error as Base64Error
from re import Match, fullmatch
from typing import Any, ClassVar
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup
from yarl import URL

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError
from ..models import (
    Author,
    ImageContent,
    ParseResult,
    Platform,
    SendGroup,
    TextContent,
    VideoContent,
)
from ..utils.article import article_contents
from ..utils.url import is_trusted_https_url
from ..utils.webpage import MOBILE_PAGE_HEADERS, fetch_public_page, read_page_body
from .base import BaseParser, handle


class ToutiaoParser(BaseParser):
    """Read embedded public content and resolve its published playback URL."""

    platform: ClassVar[Platform] = Platform("toutiao", "今日头条")
    CONTENT_PATH = r"/(?P<kind>article|video|w)/(?P<id>[1-9]\d{0,19})/?"
    PAGE_DOMAINS = ("toutiao.com",)
    IMAGE_DOMAINS = ("toutiaoimg.com", "toutiaostatic.com", "byteimg.com", "pstatp.com")
    VIDEO_DOMAINS = ("toutiaovod.com", "bytecdn.cn", "pstatp.com")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    @handle(
        "toutiao.com/",
        rf"(?<![\w.@/-])https?://(?:(?:www\.|m\.)?toutiao\.com{CONTENT_PATH}"
        r"|m\.toutiao\.com/(?P<short>is/[\w-]{1,64})/?)(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_link(self, searched: Match[str]) -> ParseResult:
        """Resolve the public content URL and assemble the returned article.

        Args:
            searched: The matched content URL or share link.

        Returns:
            The article, post or video available at the canonical URL.
        """
        expected_kind, expected_id, short = searched.group("kind", "id", "short")
        path = short or f"{expected_kind}/{expected_id}"
        html, final_url = await fetch_public_page(
            self.session,
            f"https://m.toutiao.com/{path}/",
            self.PAGE_DOMAINS,
            headers=MOBILE_PAGE_HEADERS,
        )
        page = BeautifulSoup(html, "html.parser")
        final = urlsplit(final_url)
        route = fullmatch(self.CONTENT_PATH, final.path)
        if short and not route:
            canonical = page.select_one(
                'link[rel="canonical"], meta[property="og:url"]'
            )
            href = (
                (canonical.get("href") or canonical.get("content"))
                if canonical
                else None
            )
            if isinstance(href, str) and is_trusted_https_url(href, self.PAGE_DOMAINS):
                route = fullmatch(self.CONTENT_PATH, urlsplit(href).path)
                if route:
                    html, final_url = await fetch_public_page(
                        self.session,
                        f"https://m.toutiao.com/{route['kind']}/{route['id']}/",
                        self.PAGE_DOMAINS,
                        headers=MOBILE_PAGE_HEADERS,
                    )
                    page = BeautifulSoup(html, "html.parser")
                    final_route = fullmatch(self.CONTENT_PATH, urlsplit(final_url).path)
                    if final_route is None or final_route.groups() != route.groups():
                        route = None
        if route is None or (
            expected_id and route.groups() != (expected_kind, expected_id)
        ):
            raise ContentUnavailableError("头条链接未指向可解析的公开内容")
        kind, content_id = route.groups()
        url = f"https://m.toutiao.com/{kind}/{content_id}/"

        state: dict[str, Any] = {}
        for script in page.find_all("script"):
            encoded = (script.string or "").strip()
            if not encoded.lower().startswith("%7b"):
                continue
            decoded = unquote(encoded)
            if '"articleInfo"' not in decoded:
                continue
            try:
                state = json.loads(decoded)
            except json.JSONDecodeError:
                continue
            break
        article = state.get("articleInfo") or {}
        base = ((article.get("thread") or {}).get("threadBase")) or {}
        ids = {
            str(container[key])
            for container in (article, base)
            for key in ("gid", "articleId", "groupId", "itemId")
            if container.get(key)
        }
        if not article or (ids and content_id not in ids):
            raise ContentUnavailableError("头条页面未提供对应的公开正文")

        body = (
            article.get("content")
            or base.get("richContent")
            or base.get("content")
            or ""
        )
        contents = article_contents(body, url, self.IMAGE_DOMAINS, self.downloader)
        if not any(isinstance(item, ImageContent) for item in contents):
            images = next(
                (
                    base[key]
                    for key in (
                        "largeImageList",
                        "originImageList",
                        "ugcCutImageList",
                        "thumbImageList",
                    )
                    if base.get(key)
                ),
                [],
            )
            for image in images:
                urls = [image.get("url"), image.get("webUrl")]
                urls.extend(
                    item.get("url")
                    for item in image.get("urlList") or image.get("url_list") or []
                )
                for candidate in urls:
                    if not isinstance(candidate, str) or not candidate:
                        continue
                    source = urljoin(url, candidate)
                    if is_trusted_https_url(source, self.IMAGE_DOMAINS):
                        contents.append(
                            ImageContent(
                                self.downloader.download(
                                    source,
                                    default_suffix=".jpg",
                                    headers={"Referer": url},
                                )
                            )
                        )
                        break

        title = (
            article.get("title")
            or base.get("title")
            or (state.get("seoTDK") or {}).get("title")
            or ""
        )
        token = article.get("playAuthTokenV2")
        if kind == "video" or (kind == "w" and token):
            contents.append(await self._video(token, content_id, url, article, title))
        if not contents:
            raise ContentUnavailableError("头条内容未返回可用的正文或媒体")
        author = (
            (article.get("mediaUser") or {}).get("screenName")
            or article.get("detailSource")
            or (((base.get("user") or {}).get("info") or {}).get("name"))
        )
        created = str(article.get("publishTime") or base.get("createTime") or "")
        return self.result(
            url=url,
            title=title,
            author=Author(author) if author else None,
            timestamp=int(created) // (1000 if len(created) > 10 else 1)
            if created.isdecimal()
            else None,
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

    async def _video(
        self,
        token: str | None,
        content_id: str,
        url: str,
        article: dict[str, Any],
        title: str,
    ) -> VideoContent:
        """Resolve an MP4 using the public playback query embedded in the page.

        Args:
            token: Playback metadata published in the page state.
            content_id: The validated public content identifier.
            url: The canonical page URL.
            article: The decoded article metadata.
            title: The video title.

        Returns:
            A video with lazy download and public cover sources.

        Raises:
            ContentUnavailableError: Playback details are missing or unavailable.
        """
        if not token:
            raise ContentUnavailableError("头条视频未提供公开播放地址")
        try:
            decoded = json.loads(
                base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
            )
            query = decoded["GetPlayInfoToken"].replace(r"\u0026", "&")
            if parse_qs(query).get("Action") != ["GetPlayInfo"]:
                raise ValueError("Unexpected playback action")
        except (Base64Error, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ContentUnavailableError("头条视频播放信息无效") from exc
        # Keep the original encoding of the parameters covered by the signature.
        playback = URL(f"https://vod.bytedanceapi.com/?{query}", encoded=True)
        async with self.session.get(playback, allow_redirects=False) as response:
            if response.status != 200:
                raise ContentUnavailableError("头条视频暂不可播放")
            payload = json.loads(await read_page_body(response))
        variants = (
            ((payload.get("Result") or {}).get("Data") or {}).get("PlayInfoList")
        ) or []
        ranked = sorted(
            variants, key=lambda item: int(item.get("Bitrate") or 0), reverse=True
        )
        sources = tuple(
            dict.fromkeys(
                item["MainPlayUrl"]
                for item in ranked
                if item.get("Format", "mp4").lower() == "mp4"
                and is_trusted_https_url(
                    item.get("MainPlayUrl") or "", self.VIDEO_DOMAINS
                )
            )
        )
        if not sources:
            raise ContentUnavailableError("头条视频未返回可用的公开 MP4")
        cover = article.get("posterUrl") or ""
        return VideoContent(
            self.downloader.download(
                sources[0],
                file_name=f"toutiao_{content_id}.mp4",
                backup_urls=sources[1:],
            ),
            cover=self.downloader.download(
                cover, default_suffix=".jpg", headers={"Referer": url}
            )
            if is_trusted_https_url(cover, self.IMAGE_DOMAINS)
            else None,
            title=title,
        )
