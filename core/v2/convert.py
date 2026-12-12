"""把上游 v2 解析结果转换为移植版既有的数据模型，复用现有发送逻辑。"""

from __future__ import annotations

from ..data import (
    Author,
    DynamicContent,
    FileContent,
    GraphicsContent,
    ImageContent,
    ParseResult,
    Platform,
    SendGroup,
    TextContent,
    VideoContent,
)
from .models import (
    AudioContent as V2AudioContent,
    DynamicContent as V2DynamicContent,
    FileContent as V2FileContent,
    GraphicsContent as V2GraphicsContent,
    ImageContent as V2ImageContent,
    ParseResult as V2ParseResult,
    TextContent as V2TextContent,
    VideoContent as V2VideoContent,
)


def convert_content(content: object) -> object | None:
    """把单个 v2 内容组件转换为移植版组件，未支持的组件返回 None。"""
    if isinstance(content, V2TextContent):
        return TextContent(content.text)
    if isinstance(content, V2ImageContent):
        return ImageContent(content.source)
    if isinstance(content, V2GraphicsContent):
        return GraphicsContent(content.source, content.text or None, content.alt or None)
    if isinstance(content, V2VideoContent):
        return VideoContent(content.source, content.cover, content.duration)
    if isinstance(content, V2AudioContent):
        # 移植版发送链路没有语音段，按文件上传处理
        return FileContent(content.source, None)
    if isinstance(content, V2DynamicContent):
        return DynamicContent(content.source, content.gif_path)
    if isinstance(content, V2FileContent):
        return FileContent(content.source, content.name or None)
    return None


def convert_contents(contents: list[object]) -> list[object]:
    """按原顺序转换内容列表，跳过不支持的组件。"""
    converted: list[object] = []
    for content in contents:
        legacy = convert_content(content)
        if legacy is not None:
            converted.append(legacy)
    return converted


def convert_result(result: V2ParseResult) -> ParseResult:
    """把 v2 解析结果整体转换为移植版结果。"""
    author = None
    if result.author is not None:
        author = Author(
            name=result.author.name,
            avatar=result.author.avatar,
            description=result.author.description or None,
        )
    send_groups = []
    for group in result.send_groups:
        contents = convert_contents(list(group.contents))
        # 上游在无卡片模式下会把标题作为首条文本塞进发送分组，移植版标题由头部消息发送
        if (
            len(contents) > 1
            and isinstance(contents[0], TextContent)
            and contents[0].text.strip() == (result.title or "").strip()
        ):
            contents.pop(0)
        send_groups.append(SendGroup(contents=contents, render_card=group.render_card))
    return ParseResult(
        platform=Platform(result.platform.name, result.platform.display_name),
        author=author,
        title=result.title or None,
        text=result.text or None,
        timestamp=result.timestamp,
        url=result.url,
        contents=convert_contents(list(result.contents)),
        send_groups=send_groups,
        extra=dict(result.extra),
        repost=convert_result(result.repost) if result.repost is not None else None,
    )
