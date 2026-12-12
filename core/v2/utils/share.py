"""Extract target links from share cards."""

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .url import is_trusted_https_url

URL_RE = re.compile(r"https?://[^\s\"'<>\\]+")

PRIORITY_PATHS = (
    ("miniapp", "legacyUrl"),
    ("miniapp", "pcJumpUrl"),
    ("miniapp", "jumpUrl"),
    ("miniapp", "sourceUrl"),
    ("miniapp", "url"),
    ("detail_1", "qqdocurl"),
    ("detail_1", "jumpUrl"),
    ("detail_1", "url"),
    ("detail_1", "sourceUrl"),
    ("detail_1", "shareUrl"),
    ("detail_1", "targetUrl"),
    ("news", "jumpUrl"),
    ("news", "url"),
    ("news", "sourceUrl"),
    ("news", "shareUrl"),
    ("music", "musicUrl"),
    ("music", "jumpUrl"),
    ("music", "url"),
)

PREFERRED_KEYWORDS = (
    "mobile.qzone.qq.com/l",
    "h5.qzone.qq.com/ugc/share",
    "m.qzone.qq.com",
    "user.qzone.qq.com",
    "qzone.qq.com",
    "b23.tv",
    "bili2233.cn",
    "bilibili.com",
    "xhslink.cn",
    "xhslink.com",
    "xiaohongshu.com",
)

QQ_CARD_TARGET_KEYS = (
    "jump_url",
    "jumpurl",
    "qqdocurl",
    "pcjumpurl",
    "legacyurl",
    "targeturl",
    "shareurl",
    "sourceurl",
    "musicurl",
    "_url",
    "url",
)
QQ_CARD_ASSET_KEYS = {
    "attachments",
    "avatar",
    "cover",
    "icon",
    "image",
    "img",
    "logo",
    "pic",
    "preview",
    "source_logo",
    "sourcelogo",
}
QQ_CARD_FIELD_RE = re.compile(r"^\s*([a-zA-Z0-9_]+)\s*[:：]\s*(.+)$")


@dataclass(frozen=True, slots=True)
class QQChannelCard:
    """Public fields needed to resolve a QQ Channel post card."""

    url: str
    feed_id: str = ""
    title: str = ""
    cover: str = ""


def extract_qqchannel_card(data: object) -> QQChannelCard | None:
    """Read the channel target and its matching metadata from a QQ card.

    Args:
        data: QQ JSON card or the official adapter's card wrapper.

    Returns:
        The validated public fields, or None for other cards.
    """
    pending = [data]
    for _ in range(64):
        if not pending:
            return None
        payload = pending.pop()
        if isinstance(payload, str) and len(payload) <= 256 * 1024:
            try:
                pending.append(json.loads(payload))
            except (ValueError, RecursionError):
                continue
        elif isinstance(payload, list):
            pending.extend(reversed(payload[:32]))
        elif isinstance(payload, dict):
            meta = payload.get("meta")
            feed = meta.get("feed") if isinstance(meta, dict) else None
            if not isinstance(feed, dict):
                pending.extend(
                    payload[key]
                    for key in ("ark_data", "ark", "kv", "value")
                    if key in payload
                )
                continue
            url = feed.get("jumpUrl")
            if (
                not isinstance(url, str)
                or len(url) > 8192
                or not is_trusted_https_url(url, ("pd.qq.com",), allow_fragment=False)
            ):
                continue
            parsed = urlsplit(url)
            if parsed.hostname != "pd.qq.com" or parsed.path != "/qqweb/qunpro/share":
                continue
            params = (
                parse_qs(parsed.query, max_num_fields=128)
                if parsed.query.count("&") < 128
                else {}
            )
            if not any(
                len(values) == 1 and re.fullmatch(pattern, values[0])
                for key, pattern in (
                    ("contentID", r"[A-Za-z0-9_-]{1,128}"),
                    ("attaContentID", r"[A-Fa-f0-9]{1,128}"),
                )
                if (values := params.get(key))
            ):
                continue
            business = feed.get("busiData")
            if isinstance(business, str) and len(business) <= 32768:
                try:
                    business = json.loads(business)
                except (ValueError, RecursionError):
                    business = None
            share = (
                business.get("share_biz_data") if isinstance(business, dict) else None
            )
            feed_id = (
                share.get("feed_id") if isinstance(share, dict) else None
            ) or feed.get("ark_reserved3")
            title = feed.get("title") or payload.get("prompt")
            cover = feed.get("cover")
            return QQChannelCard(
                url=url,
                feed_id=feed_id
                if isinstance(feed_id, str)
                and re.fullmatch(r"B_[A-Za-z0-9_-]{1,190}", feed_id)
                else "",
                title=" ".join(title.removeprefix("[分享帖子]").split())[:300]
                if isinstance(title, str)
                else "",
                cover=cover if isinstance(cover, str) and len(cover) <= 8192 else "",
            )
    return None


def _iter_json_string_values(obj: Any):
    if isinstance(obj, dict):
        for value in obj.values():
            yield from _iter_json_string_values(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_json_string_values(item)
    elif isinstance(obj, str):
        yield obj


def _clean_embedded_url(value: str) -> str:
    return unquote(value.strip().replace("\\/", "/"))


def extract_json_url(data: dict | str) -> str | None:
    """Extract a target URL from a JSON share card.

    Args:
        data: Decoded card data or its JSON representation.

    Returns:
        The preferred target URL, or None if the card contains no usable URL.
    """
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return None

    if not isinstance(data, dict):
        return None

    meta = data.get("meta")
    if not isinstance(meta, dict):
        meta = {}

    # Prefer the fields that explicitly identify the share target.
    for key1, key2 in PRIORITY_PATHS:
        node = meta.get(key1)
        if not isinstance(node, dict):
            continue
        value = node.get(key2)
        if not isinstance(value, str):
            continue
        match = URL_RE.search(_clean_embedded_url(value))
        if match:
            return match.group(0)

    # Some OneBot cards place the target URL in nested fields.
    candidates: list[str] = []
    for value in _iter_json_string_values(data):
        cleaned = _clean_embedded_url(value)
        candidates.extend(match.group(0) for match in URL_RE.finditer(cleaned))

    if not candidates:
        return None

    for keyword in PREFERRED_KEYWORDS:
        for url in candidates:
            if keyword in url:
                return url

    return candidates[0]


def extract_qq_card_url(text: str, raw_data: object = None) -> str | None:
    """Extract a target URL from a QQ Official share card.

    Args:
        text: Plain message or quoted text exposed by AstrBot.
        raw_data: Raw QQ message payload or quoted message element.

    Returns:
        The preferred jump URL, or None if no card target is present.
    """
    data = raw_data if isinstance(raw_data, dict) else {}
    ark = data.get("ark_data") or data.get("ark")
    is_card = str(data.get("message_type")) == "3"
    if not ark and not is_card and "卡片消息" not in text:
        return None

    # Ark fields can be direct keys or entries in a key/value list.
    fields: list[tuple[str, str]] = []
    pending = [ark or data] if ark or is_card else []
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            key, value = node.get("key"), node.get("value")
            if isinstance(key, str) and key.lower() in QQ_CARD_ASSET_KEYS:
                continue
            if isinstance(key, str) and isinstance(value, str):
                fields.append((key.lower(), value))
            for key, value in node.items():
                name = key.lower()
                if name in QQ_CARD_TARGET_KEYS and isinstance(value, str):
                    fields.append((name, value))
            pending.extend(
                value
                for key, value in reversed(node.items())
                if key.lower() not in QQ_CARD_ASSET_KEYS
            )
        elif isinstance(node, list):
            pending.extend(reversed(node))
        elif isinstance(node, str) and node.lstrip().startswith(("{", "[")):
            try:
                pending.append(json.loads(node))
            except (ValueError, RecursionError):
                continue

    for line in text.splitlines():
        if match := QQ_CARD_FIELD_RE.match(line):
            fields.append((match[1].lower(), match[2]))

    for target_key in QQ_CARD_TARGET_KEYS:
        for key, value in fields:
            if key == target_key:
                # Preserve percent escapes within an already usable URL.
                cleaned = value.strip().replace("\\/", "/")
                if match := URL_RE.search(cleaned) or URL_RE.search(unquote(cleaned)):
                    return match.group(0)
    return None
