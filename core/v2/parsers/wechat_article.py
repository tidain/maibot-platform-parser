"""Parse public WeChat Official Account articles."""

from datetime import datetime
from html import unescape
from re import Match, search
from typing import ClassVar
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup
from bs4.element import Comment, NavigableString, Tag

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError, VerificationRequiredError
from ..models import (
    Author,
    Content,
    ImageContent,
    ParseResult,
    Platform,
    SendGroup,
    TextContent,
)
from ..utils.url import is_trusted_https_url
from ..utils.webpage import read_page_body
from .base import BaseParser, handle


class WeChatArticleParser(BaseParser):
    """Extract the public article body in text and image order."""

    platform: ClassVar[Platform] = Platform("wechat_article", "微信公众号")
    IMAGE_DOMAINS = ("qpic.cn", "qlogo.cn", "mmbiz.qlogo.cn", "weixin.qq.com")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    async def _fetch_article_html(self, url: str) -> str:
        """Request the public article with desktop browser headers.

        Args:
            url: HTTPS URL of the article.

        Returns:
            The decoded article HTML.

        Raises:
            ContentUnavailableError: The URL is unsupported or the article is unavailable.
            VerificationRequiredError: WeChat redirects to its verification page.
            ClientResponseError: The response has an unexpected HTTP status.
        """
        domains = ("mp.weixin.qq.com",)
        if not is_trusted_https_url(url, domains):
            raise ContentUnavailableError("公众号文章链接无效")
        headers = {
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "image/avif,image/webp,*/*;q=0.8"
            ),
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": url,
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        }
        async with self.session.get(
            url, headers=headers, allow_redirects=False
        ) as response:
            if 300 <= response.status < 400:
                destination = urljoin(url, response.headers.get("Location", ""))
                if not is_trusted_https_url(destination, domains):
                    raise ContentUnavailableError("网页跳转到不受支持的地址")
                if urlsplit(destination).path == "/mp/wappoc_appmsgcaptcha":
                    raise VerificationRequiredError("微信公众号要求在官方页面完成验证")
                raise ContentUnavailableError(
                    "公众号文章链接发生跳转，请使用最终文章链接"
                )
            if response.status in {404, 410}:
                raise ContentUnavailableError("网页不存在或已下架")
            response.raise_for_status()
            body = await read_page_body(response)
            return body.decode(response.charset or "utf-8", errors="replace")

    @handle(
        "mp.weixin.qq.com/s",
        r"(?<![\w.@/-])https?://mp\.weixin\.qq\.com/s"
        r"""(?:/[A-Za-z0-9_-]+(?:\?[^\s<>"'，。！？]*)?|\?[^\s<>"'，。！？]+)""",
    )
    async def _parse_article(self, searched: Match[str]) -> ParseResult:
        url = "https://" + searched.group(0).split("://", 1)[1]
        parsed = urlsplit(url)
        if parsed.path == "/s" and "__biz" not in parse_qs(parsed.query):
            raise ContentUnavailableError("公众号文章链接缺少文章标识")
        html = await self._fetch_article_html(url)
        page = BeautifulSoup(html, "html.parser")
        body = page.select_one("#js_content")
        if body is None:
            raise ContentUnavailableError("微信公众号文章正文不可访问")
        for node in body.select("script, style, noscript"):
            node.decompose()
        contents: list[Content] = []
        text_parts: list[str] = []
        for node in body.descendants:
            if isinstance(node, NavigableString) and not isinstance(node, Comment):
                text_parts.append(str(node))
            elif isinstance(node, Tag) and node.name == "img":
                source = (
                    node.get("data-src") or node.get("data-original") or node.get("src")
                )
                image_url = urljoin(url, source) if isinstance(source, str) else ""
                if not is_trusted_https_url(image_url, self.IMAGE_DOMAINS):
                    continue
                if text := "".join(text_parts).strip():
                    contents.append(TextContent(text))
                text_parts.clear()
                contents.append(
                    ImageContent(
                        self.downloader.download(
                            image_url, default_suffix=".jpg", headers={"Referer": url}
                        )
                    )
                )
            elif isinstance(node, Tag) and node.name in {
                "p",
                "div",
                "section",
                "li",
                "br",
                "blockquote",
            }:
                text_parts.append("\n")
        if text := "".join(text_parts).strip():
            contents.append(TextContent(text))
        if not contents:
            raise ContentUnavailableError("微信公众号文章正文为空")
        title = page.select_one("#activity-name")
        meta_title = page.find("meta", property="og:title")
        fallback = meta_title.get("content") if meta_title else None
        author = page.select_one("#js_name")
        title_text = (
            title.get_text(strip=True) if title else str(fallback or "微信公众号文章")
        )
        scripts = "\n".join(script.string or "" for script in page.find_all("script"))
        published = search(
            r"""\bvar\s+ct\s*=\s*(?P<quote>["']?)(?P<seconds>[0-9]{1,10})"""
            r"""(?P=quote)(?=\s*(?:;|$))""",
            scripts,
        )
        timestamp = int(published["seconds"]) if published else 0
        header = title_text
        if timestamp:
            published_at = datetime.fromtimestamp(timestamp, self.cfg.timezone)
            header += f"\n发布时间：{published_at:%Y-%m-%d %H:%M:%S}"

        if getattr(self.cfg.parser.wechat_article, "show_cover", None) is not False:
            meta_cover = page.select_one('meta[property="og:image"]')
            script_cover = search(
                r"""\bvar\s+msg_cdn_url\s*=\s*(["'])(.*?)\1""", scripts
            )
            for source in (
                meta_cover.get("content") if meta_cover else None,
                unescape(script_cover[2]).replace(r"\/", "/") if script_cover else None,
            ):
                if not isinstance(source, str):
                    continue
                cover_url = source.strip()
                if cover_url.startswith("//"):
                    cover_url = f"https:{cover_url}"
                if not is_trusted_https_url(cover_url, self.IMAGE_DOMAINS):
                    continue
                if not any(
                    isinstance(item, ImageContent) and item.url == cover_url
                    for item in contents
                ):
                    contents.insert(
                        0,
                        ImageContent(
                            self.downloader.download(
                                cover_url,
                                default_suffix=".jpg",
                                headers={"Referer": url},
                            )
                        ),
                    )
                break

        return self.result(
            url=url,
            title=title_text,
            author=Author(author.get_text(strip=True)) if author else None,
            timestamp=timestamp or None,
            text="\n".join(
                item.text for item in contents if isinstance(item, TextContent)
            ),
            contents=contents,
            send_groups=[
                SendGroup(contents=[TextContent(header), *contents], render_card=False)
            ],
        )
