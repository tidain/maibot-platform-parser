"""Provide the downloaders available to parsers."""

from .aiohttp import AiohttpDownloader
from .base import BaseDownloader
from .ytdlp import YtDlpDownloader

__all__ = [
    "AiohttpDownloader",
    "BaseDownloader",
    "YtDlpDownloader",
]
