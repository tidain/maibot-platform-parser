"""Parse Xiaoheihe post bodies into ordered text, images, and live photos."""

import html
import json
import re
from dataclasses import dataclass

from ...utils.url import is_trusted_https_url


@dataclass(slots=True)
class BodySegment:
    """A text or image block with an optional live clip."""

    kind: str
    value: str
    clip_url: str = ""


def parse_body_segments(
    raw_text: object, *, use_original_image: bool = True
) -> list[BodySegment]:
    """Parse the post body into ordered text and image segments.

    Args:
        raw_text: Raw body payload, usually a JSON string.
        use_original_image: Whether to remove image resizing parameters.

    Returns:
        Text and image segments in the order they appear in the post.
    """
    if not isinstance(raw_text, str) or not raw_text.strip():
        return []
    try:
        blocks = json.loads(raw_text)
    except json.JSONDecodeError:
        cleaned = clean_text(raw_text)
        return [BodySegment("text", cleaned)] if cleaned else []

    if not isinstance(blocks, list):
        cleaned = clean_text(raw_text)
        return [BodySegment("text", cleaned)] if cleaned else []

    segments: list[BodySegment] = []
    seen_images: set[str] = set()

    def push_text(value: str) -> None:
        value = value.strip()
        if not value:
            return
        if segments and segments[-1].kind == "text":
            segments[-1].value += "\n\n" + value
        else:
            segments.append(BodySegment("text", value))

    def push_image(url: str, clip_url: str = "") -> None:
        dedup_key = _image_dedup_key(url)
        if url and dedup_key and dedup_key not in seen_images:
            seen_images.add(dedup_key)
            segments.append(BodySegment("image", url, clip_url))

    for block in blocks:
        if not isinstance(block, dict):
            continue

        block_type = str(block.get("type") or "")
        if block_type == "img":
            clip_url = html.unescape(str(block.get("live_url") or "").strip())
            push_image(
                _normalize_image_url(
                    str(block.get("url") or "").strip(), use_original_image
                ),
                clip_url if is_trusted_https_url(clip_url, ("max-c.com",)) else "",
            )
            continue

        html_text = str(block.get("text") or "")
        if html_text:
            for kind, value in _parse_html_block_segments(
                html_text, use_original_image
            ):
                if kind == "text":
                    push_text(value)
                else:
                    push_image(value)

    return segments


def _parse_html_block_segments(
    html_block: str, use_original_image: bool
) -> list[tuple[str, str]]:
    segments: list[tuple[str, str]] = []
    for part in re.split(r"(<img\b[^>]*>)", html_block, flags=re.I):
        if not part:
            continue
        if re.fullmatch(r"<img\b[^>]*>", part, flags=re.I):
            matched = re.search(
                r"data-original=\"([^\"]+)\"|src=\"([^\"]+)\"", part, re.I
            )
            if matched:
                url = _normalize_image_url(
                    matched.group(1) or matched.group(2) or "", use_original_image
                )
                if url:
                    segments.append(("image", url))
        else:
            text = _html_block_to_text(part)
            if text:
                segments.append(("text", text))
    return segments


def _normalize_image_url(url: str, use_original_image: bool) -> str:
    if not url:
        return ""
    url = html.unescape(url)
    if not url.startswith("http"):
        return ""
    if "/bbs/" not in url and not (
        "/live/" in url and is_trusted_https_url(url, ("max-c.com",))
    ):
        return ""
    # Drop the CDN resize and compression parameters to retrieve the original.
    if "imageMogr2" in url and use_original_image:
        url = url.split("?", 1)[0]
    return url


def _image_dedup_key(url: str) -> str:
    if not url:
        return ""
    base = url.split("?", 1)[0]
    base = base.replace("imgheybox1.max-c.com", "imgheybox.max-c.com")
    return base


def _html_block_to_text(html_block: str) -> str:
    fragment = html.unescape(html_block)
    fragment = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    fragment = re.sub(r"</p>\s*<p[^>]*>", "\n", fragment, flags=re.I)
    fragment = re.sub(r"<img\b[^>]*>", "", fragment, flags=re.I)
    fragment = re.sub(r"<[^>]+>", "", fragment)
    lines = [clean_text(line) for line in fragment.splitlines()]
    lines = [line for line in lines if line]
    return "\n\n".join(lines).strip()


def clean_text(text: str) -> str:
    text = html.unescape(text.replace("\xa0", " "))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
