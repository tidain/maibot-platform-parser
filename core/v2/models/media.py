"""Define media sources and the results of loading them."""

from asyncio import Lock
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class MediaSource:
    """保存媒体直链，并按需获取本地文件"""

    __slots__ = ("_load", "_lock", "_path", "_url")

    def __init__(
        self,
        load: Callable[[], Awaitable[Path]] | None = None,
        *,
        url: str = "",
        path: Path | None = None,
    ) -> None:
        """创建媒体来源

        Args:
            load: 按需加载媒体并返回本地路径的异步函数
            url: 已知的媒体直链，未知时为空
            path: 已有的本地文件路径

        Raises:
            ValueError: 未提供本地路径和加载函数
        """
        if path is None and load is None:
            raise ValueError("A media source requires a local path or a loader")
        self._url = url
        self._load = load
        self._lock = Lock()
        self._path = path

    def __await__(self) -> Generator[Any, None, Path]:
        return self.get_path().__await__()

    @staticmethod
    def from_path(path: Path) -> "MediaSource":
        """从已有的本地文件创建媒体来源"""

        return MediaSource(path=path)

    @staticmethod
    def from_url(url: str, load: Callable[[], Awaitable[Path]]) -> "MediaSource":
        """从已知的媒体直链创建媒体来源

        Args:
            url: 媒体直链
            load: 按需加载媒体并返回本地路径的异步函数

        Returns:
            可按需加载的媒体来源
        """
        return MediaSource(load, url=url)

    @property
    def origin(self) -> "MediaSource":
        """持有直链和下载状态的原始媒体来源"""
        source: MediaSource | None = getattr(self, "source", None)
        return source.origin if source is not None else self

    @property
    def url(self) -> str:
        """媒体直链，未知时为空"""
        return self.origin._url

    @url.setter
    def url(self, value: str) -> None:
        """记录解析或加载时取得的直链"""
        self.origin._url = value

    @property
    def path(self) -> Path | None:
        """媒体的本地文件路径，尚未获取时为 None"""
        return self.origin._path

    async def get_path(self) -> Path:
        """获取本地文件路径，并发调用共用同一次成功加载的结果"""
        origin = self.origin
        async with origin._lock:
            if origin._path is None:
                assert origin._load is not None
                origin._path = await origin._load()
            return origin._path

    def __repr__(self) -> str:
        if self._path is not None:
            return f"path={self._path.name}"
        return "on-demand media"


@dataclass(frozen=True, slots=True)
class MediaUpdate:
    """Report the outcome of loading a source from a parse result."""

    source: MediaSource
    path: Path | None = None
    error: Exception | None = None
    size_bytes: int | None = None
