"""Define content components for parse results."""

from dataclasses import dataclass
from pathlib import Path

from .media import MediaSource


class Content:
    """解析内容组件的基类"""

    __slots__ = ()


@dataclass(repr=False, slots=True, eq=False)
class TextContent(Content):
    """文本内容"""

    text: str
    """正文"""

    def __repr__(self) -> str:
        return f"TextContent(text={self.text})"


@dataclass(slots=True)
class ImageContent(Content, MediaSource):
    """图片及其元数据"""

    source: MediaSource
    """图片的媒体来源"""
    dimensions: tuple[int, int] | None = None
    """图片的宽和高，单位为像素"""
    alt: str = ""
    """图片的替代文本"""
    size: int = 0
    """图片大小，单位为字节，未知时为 0"""
    format: str = ""
    """加载后的图片格式，小写且不带点，未知时为空"""


@dataclass(slots=True)
class AudioContent(Content, MediaSource):
    """音频及其元数据"""

    source: MediaSource
    """音频的媒体来源"""
    duration: float = 0.0
    """音频时长，单位为秒，未知时为 0"""
    title: str = ""
    """音频标题，如曲名"""
    artists: str = ""
    """艺人名称，多位艺人以逗号分隔"""
    album: str = ""
    """所属专辑的名称"""
    cover: MediaSource | None = None
    """音频封面的媒体来源"""
    transcript: str = ""
    """音频的文字转录"""
    size: int = 0
    """音频大小，单位为字节，未知时为 0"""
    format: str = ""
    """加载后的音频格式，小写且不带点，未知时为空"""


@dataclass(slots=True)
class VideoContent(Content, MediaSource):
    """视频及其元数据"""

    source: MediaSource
    """视频的媒体来源"""
    cover: MediaSource | None = None
    """视频封面的媒体来源"""
    duration: float = 0.0
    """视频时长，单位为秒，未知时为 0"""
    title: str = ""
    """视频标题，如分集标题"""
    dimensions: tuple[int, int] | None = None
    """视频画面的宽和高，单位为像素"""
    size: int = 0
    """视频大小，单位为字节，未知时为 0"""
    format: str = ""
    """加载后的视频格式，小写且不带点，未知时为空"""


@dataclass(slots=True)
class FileContent(Content, MediaSource):
    """可下载的文件附件"""

    source: MediaSource
    """附件的媒体来源"""
    name: str = ""
    """用于展示或保存的文件名"""
    size: int = 0
    """文件大小，单位为字节，未知时为 0"""


@dataclass(slots=True)
class DynamicContent(Content, MediaSource):
    """可配有静态预览图的动态片段"""

    source: MediaSource
    """动态片段的媒体来源"""
    preview: ImageContent | None = None
    """与动态片段对应的静态预览图"""
    gif_path: Path | None = None
    """可选的本地 GIF 文件路径"""
    size: int = 0
    """动态片段大小，单位为字节，未知时为 0"""
    format: str = ""
    """加载后的动态片段格式，小写且不带点，未知时为空"""


@dataclass(slots=True)
class GraphicsContent(Content, MediaSource):
    """由图片和配文组成的图文内容"""

    source: MediaSource
    """配图的媒体来源"""
    text: str = ""
    """随图片一起展示的文字"""
    alt: str = ""
    """图片的替代文本"""
    dimensions: tuple[int, int] | None = None
    """图片的宽和高，单位为像素"""
    size: int = 0
    """图片大小，单位为字节，未知时为 0"""
    format: str = ""
    """加载后的配图格式，小写且不带点，未知时为空"""
