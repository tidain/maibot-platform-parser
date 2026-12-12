"""Convert public article HTML to ordered text and images."""

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from bs4.element import Comment, NavigableString, Tag

from ..downloaders import AiohttpDownloader
from ..models import Content, ImageContent, TextContent
from .url import is_trusted_https_url

_BLOCK_TAGS = {
    "blockquote",
    "br",
    "div",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "li",
    "p",
    "pre",
    "section",
    "tr",
}


def article_contents(
    body: Tag | str,
    url: str,
    image_domains: tuple[str, ...],
    downloader: AiohttpDownloader,
) -> list[Content]:
    """Extract visible text and trusted images in reading order.

    Args:
        body: The article body or an HTML fragment.
        url: Canonical article URL for relative images and the Referer.
        image_domains: Allowed image hosts and their subdomains.
        downloader: Downloader that owns the deferred media requests.

    Returns:
        Text and image components in their original order.
    """
    if isinstance(body, str):
        body = BeautifulSoup(body, "html.parser")
    for node in body.select(
        "script, style, noscript, template, iframe, button, [hidden], [aria-hidden=true]"
    ):
        node.decompose()
    contents: list[Content] = []
    parts: list[str] = []
    images: set[str] = set()
    for node in body.descendants:
        if isinstance(node, NavigableString) and not isinstance(node, Comment):
            value = str(node)
            parts.append(
                value if node.find_parent("pre") else re.sub(r"\s+", " ", value)
            )
        elif isinstance(node, Tag):
            if node.name in _BLOCK_TAGS:
                parts.append("\n")
            elif node.name == "img":
                source = (
                    node.get("data-src") or node.get("data-original") or node.get("src")
                )
                if not isinstance(source, str) or not source.strip():
                    continue
                try:
                    image_url = urljoin(url, source.strip())
                except ValueError:
                    continue
                if image_url.startswith("http://"):
                    image_url = "https://" + image_url.removeprefix("http://")
                if image_url in images or not is_trusted_https_url(
                    image_url, image_domains
                ):
                    continue
                value = "".join(parts).strip("\n\r")
                if value.strip():
                    contents.append(TextContent(value))
                parts.clear()
                images.add(image_url)
                contents.append(
                    ImageContent(
                        downloader.download(
                            image_url, default_suffix=".jpg", headers={"Referer": url}
                        )
                    )
                )
    value = "".join(parts).strip("\n\r")
    if value.strip():
        contents.append(TextContent(value))
    return contents
