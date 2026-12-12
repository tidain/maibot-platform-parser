"""Extract game details and media URLs from Xiaoheihe page data."""

import html
import json
import re
from typing import Any

from ...exception import ParseException


def extract_game_root(html_text: str, appid: str) -> dict[str, Any]:
    """Locate a game entry in the page's Nuxt state.

    Args:
        html_text: Raw game page HTML.
        appid: Game identifier to match.

    Returns:
        The closest matching game entry.

    Raises:
        ParseException: The page has no usable Nuxt state or game entry.
    """
    payload = _extract_nuxt_data_payload(html_text)
    if not payload:
        raise ParseException("小黑盒游戏页未找到 __NUXT_DATA__")
    root = _devalue_resolve_root(payload)
    game = _find_best_game_dict(root, appid)
    if not game:
        raise ParseException("小黑盒游戏页未找到游戏详情数据")
    return game


def _extract_nuxt_data_payload(html_text: str) -> list[Any] | None:
    matched = re.search(
        r'<script[^>]+id="__NUXT_DATA__"[^>]*>(.*?)</script>',
        html_text,
        re.S | re.I,
    )
    if not matched:
        return None
    raw = matched.group(1).strip()
    try:
        payload = json.loads(raw)
    except Exception:
        return None
    return payload if isinstance(payload, list) else None


def _devalue_resolve_root(payload: list[Any]) -> Any:
    total = len(payload)
    memo: dict[int, Any] = {}
    resolving: set[int] = set()

    def resolve(value: Any) -> Any:
        if isinstance(value, int) and 0 <= value < total:
            return resolve_index(value)
        if isinstance(value, list):
            if (
                len(value) == 2
                and isinstance(value[0], str)
                and value[0]
                in {
                    "ShallowReactive",
                    "Reactive",
                    "Ref",
                    "ShallowRef",
                    "Readonly",
                    "ShallowReadonly",
                }
            ):
                return resolve(value[1])
            return [resolve(item) for item in value]
        if isinstance(value, dict):
            return {k: resolve(v) for k, v in value.items()}
        return value

    def resolve_index(index: int) -> Any:
        if index in memo:
            return memo[index]
        if index in resolving:
            return None
        resolving.add(index)
        memo[index] = None
        memo[index] = resolve(payload[index])
        resolving.remove(index)
        return memo[index]

    return resolve(0)


def _find_best_game_dict(root: Any, appid: str) -> dict[str, Any] | None:
    best: dict[str, Any] | None = None
    best_score = -1
    stack: list[Any] = [root]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            current_appid = str(current.get("appid") or "").strip()
            current_steam_appid = str(current.get("steam_appid") or "").strip()
            score = 0
            for key in (
                "about_the_game",
                "name",
                "name_en",
                "price",
                "heybox_price",
                "user_num",
                "game_award",
                "comment_stats",
                "screenshots",
                "share_url",
                "share_title",
            ):
                if key in current:
                    score += 3

            if current_appid == appid or current_steam_appid == appid:
                score += 50

            share_url = str(current.get("share_url") or "")
            if appid and appid in share_url:
                score += 20

            if str(current.get("type") or "").strip().lower() == "game":
                score += 5

            if score > best_score and score >= 12:
                best = current
                best_score = score

            for value in current.values():
                if isinstance(value, (dict, list)):
                    stack.append(value)
        elif isinstance(current, list):
            for value in current:
                if isinstance(value, (dict, list)):
                    stack.append(value)
    return best


def pick_steam_appid(game: dict[str, Any], fallback_appid: str) -> int | None:
    value = game.get("steam_appid") or fallback_appid
    try:
        return int(str(value).strip())
    except Exception:
        return None


def build_game_title(game: dict[str, Any]) -> str:
    name = str(game.get("name") or "").strip()
    name_en = str(game.get("name_en") or "").strip()
    if name and name_en:
        return f"{name}（{name_en}）"
    return name or name_en or "小黑盒游戏详情"


def build_game_desc(html_text: str, game: dict[str, Any], intro: dict[str, Any]) -> str:
    lines: list[str] = []
    intro_text = _format_game_intro_text(str(intro.get("about_the_game") or ""))
    if intro_text:
        lines.append(intro_text)

    types = _parse_game_types_from_html(html_text)
    if types:
        lines.append(f"类型：{types}")

    score = str(game.get("score") or "").strip()
    score_comment = (
        (game.get("comment_stats") or {}).get("score_comment")
        if isinstance(game.get("comment_stats"), dict)
        else None
    )
    if score:
        if isinstance(score_comment, int) and score_comment > 0:
            lines.append(
                f"小黑盒评分：{score}（{_format_people_count(score_comment)}）"
            )
        else:
            lines.append(f"小黑盒评分：{score}")

    release_date = _format_cn_ymd_to_dotted(str(intro.get("release_date") or ""))
    if release_date:
        lines.append(f"发布时间：{release_date}")

    developer = _extract_company_text(intro.get("developers"))
    if developer:
        lines.append(f"开发商：{developer}")
    publisher = _extract_company_text(intro.get("publishers"))
    if publisher:
        lines.append(f"发行商：{publisher}")

    if isinstance(game.get("price"), dict):
        price_data = game["price"]
        price = str(
            price_data.get("initial") or price_data.get("current") or ""
        ).strip()
        if price:
            lines.append(f"价格：¥ {price.replace('¥', '').strip()}")
        lowest_price = str(price_data.get("lowest_price") or "").strip()
        if lowest_price:
            lines.append(f"史低价格：¥ {lowest_price.replace('¥', '').strip()}")

    if isinstance(game.get("heybox_price"), dict):
        cost_coin = game["heybox_price"].get("cost_coin")
        yuan = _format_yuan_from_coin(cost_coin)
        if yuan:
            lines.append(f"当前价格：¥ {yuan}")

    return "\n\n".join(line for line in lines if line).strip()


def _parse_game_types_from_html(html_text: str) -> str:
    group1 = ""
    group2_tags: list[str] = []
    matched = re.search(
        r'<div class="row-2">.*?<div class="tags">(.*?)</div></div>',
        html_text,
        re.S | re.I,
    )
    tags_html = matched.group(1) if matched else ""
    if tags_html:
        matched_group = re.search(
            r'<div class="tag common"[^>]*>(.*?)</div>', tags_html, re.S | re.I
        )
        if matched_group:
            spans = re.findall(
                r"<span[^>]*>(.*?)</span>", matched_group.group(1), re.S | re.I
            )
            tokens = [_strip_tags(item) for item in spans]
            tokens = [
                re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", "", token) for token in tokens
            ]
            tokens = [token for token in tokens if token]
            if tokens:
                group1 = " ".join(tokens)
        raw_tags = re.findall(r'<p class="tag"[^>]*>(.*?)</p>', tags_html, re.S | re.I)
        group2_tags = [_strip_tags(item) for item in raw_tags]
        group2_tags = [item for item in group2_tags if item]

    parts: list[str] = []
    if group1:
        parts.append(f"[ {group1} ]")
    if group2_tags:
        parts.append(f"[ {' '.join(group2_tags)} ]")
    return " ".join(parts).strip()


def extract_game_images(game: dict[str, Any], html_text: str) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()

    def add(candidate: Any) -> None:
        if not isinstance(candidate, str):
            return
        image = candidate.strip()
        if not image.startswith("http"):
            return
        image_lower = image.lower()
        if "/thumbnail/" in image_lower:
            return
        if any(host in image_lower for host in ("open.gtimg.cn", "qq.ugcimg.cn")):
            return
        if not any(
            keyword in image_lower
            for keyword in ("gameimg", "steam_item_assets", "screenshot")
        ):
            return
        key = image.split("?", 1)[0]
        if key in seen:
            return
        seen.add(key)
        result.append(image)

    screenshot_keys = (
        "screenshots",
        "screenshot_list",
        "screen_shot",
        "screen_shots",
        "images",
        "image_list",
        "game_imgs",
    )
    for key in screenshot_keys:
        value = game.get(key)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    for nested_key in ("url", "image", "img", "src"):
                        add(item.get(nested_key))
                else:
                    add(item)

    for key in ("header_img", "cover", "cover_img", "poster", "share_img"):
        add(game.get(key))

    if result:
        return result

    all_images = re.findall(
        r'https?://[^"\'\s<>]+\.(?:jpg|jpeg|png|webp)(?:\?[^"\'\s<>]*)?',
        html_text,
        re.I,
    )
    for image in all_images:
        add(image)
    return result


def extract_game_videos(
    game: dict[str, Any], html_text: str, *, video_send_mode: str | None
) -> list[tuple[str, str | None]]:
    """Select game videos from the page state and HTML.

    Args:
        game: The game entry from the page state.
        html_text: Raw game page HTML for locating additional videos.
        video_send_mode: Whether to select the first video, all videos, or none.

    Returns:
        Selected video URLs with their optional cover URLs.
    """
    mode = str(video_send_mode or "first").lower()
    if mode == "none":
        return []

    results: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    video_cover = str(game.get("video_thumb") or "").strip() or None

    def add(url: str | None):
        if not url:
            return False
        value = str(url).strip()
        if not value or value in seen:
            return False
        seen.add(value)
        results.append((value, video_cover))
        return True

    first_only = mode != "all"

    if add(game.get("video_url")) and first_only:
        return results

    matched_m3u8 = re.findall(
        r'https?://[^"\'\s<>]+\.m3u8(?:\?[^"\'\s<>]*)?', html_text, re.I
    )
    for item in matched_m3u8:
        if add(item) and first_only:
            return results

    matched_mp4 = re.findall(
        r'https?://[^"\'\s<>]+\.(?:mp4|mov)(?:\?[^"\'\s<>]*)?', html_text, re.I
    )
    for item in matched_mp4:
        if add(item) and first_only:
            return results

    return results


def _extract_company_text(items: Any) -> str:
    if not isinstance(items, list):
        return ""
    values: list[str] = []
    for item in items:
        if (
            isinstance(item, dict)
            and isinstance(item.get("value"), str)
            and item.get("value")
        ):
            values.append(item["value"])
    return ",".join(values)


def _format_people_count(count: int) -> str:
    if count >= 10000:
        return f"{count / 10000:.1f} 万人评价"
    return f"{count} 人评价"


def _format_yuan_from_coin(coin: Any) -> str:
    try:
        value = int(coin) / 1000.0
    except Exception:
        return ""
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.2f}"


def _format_game_intro_text(text: str) -> str:
    if not text:
        return ""
    stripped = _strip_tags(text)
    stripped = stripped.replace("\u3000", " ").replace("\xa0", " ")
    stripped = re.sub(r"\n{3,}", "\n\n", stripped).strip()
    return stripped


def _strip_tags(text: str) -> str:
    if not text:
        return ""
    value = re.sub(r"(?is)<script[^>]*>.*?</script>", "", text)
    value = re.sub(r"(?is)<style[^>]*>.*?</style>", "", value)
    value = re.sub(r"(?is)<video[^>]*>.*?</video>", "", value)
    value = re.sub(r"(?is)<img[^>]*>", "", value)
    value = re.sub(r"(?i)</p\s*>", "\n\n", value)
    value = re.sub(r"(?i)<p[^>]*>", "", value)
    value = re.sub(r"(?i)</div\s*>", "\n", value)
    value = re.sub(r"(?i)<div[^>]*>", "", value)
    value = re.sub(r"(?i)<li[^>]*>", "\n・", value)
    value = re.sub(r"(?i)</li\s*>", "\n", value)
    value = re.sub(r"(?i)</(ul|ol)\s*>", "\n", value)
    value = re.sub(r"(?i)</h[1-6]\s*>", "\n", value)
    value = re.sub(r"(?i)<h[1-6][^>]*>", "\n", value)
    value = re.sub(r"(?i)<br\s*/?>", "\n", value)
    value = re.sub(r"<[^>]+>", "", value)
    value = html.unescape(value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"\n{3,}", "\n\n", value).strip()
    return value


def _format_cn_ymd_to_dotted(text: str) -> str:
    if not text:
        return ""
    value = html.unescape(text).strip()
    value = re.sub(r"\s+", "", value)
    matched = re.match(r"^(\d{4})年(\d{1,2})月(\d{1,2})日?$", value)
    if matched:
        year, month, day = (
            matched.group(1),
            int(matched.group(2)),
            int(matched.group(3)),
        )
        return f"{year}.{month}.{day}"
    matched = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$", value)
    if matched:
        year, month, day = (
            matched.group(1),
            int(matched.group(2)),
            int(matched.group(3)),
        )
        return f"{year}.{month}.{day}"
    return text.strip()
