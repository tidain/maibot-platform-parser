"""通过 MaiBot SDK 向当前聊天流发送解析结果。"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from maibot_sdk.context import PluginContext


def _image_base64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


class SdkSender:
    def __init__(self, ctx: PluginContext, stream_id: str) -> None:
        self.ctx = ctx
        self.stream_id = stream_id

    async def _send(self, method: Callable[..., Awaitable[Any]], *args: Any) -> bool:
        """兼容 SDK 的 bool 和 SendResult 两种返回值。"""
        if not self.stream_id:
            self.ctx.logger.warning("缺少 MaiBot 聊天流 ID，无法发送消息")
            return False
        operation = getattr(method, "__name__", "send")
        try:
            result = await method(*args, self.stream_id)
        except Exception as exc:  # noqa: BLE001 - SDK 和宿主的异常都按发送失败处理
            self.ctx.logger.warning("MaiBot send.%s 异常 (stream_id=%s): %s", operation, self.stream_id, exc)
            return False
        sent = result.get("sent", False) if isinstance(result, dict) else result
        if not sent:
            self.ctx.logger.warning("MaiBot send.%s 失败 (stream_id=%s)", operation, self.stream_id)
        return bool(sent)

    async def text(self, text: str) -> bool:
        return await self._send(self.ctx.send.text, text)

    async def image(self, image_b64: str) -> bool:
        return await self._send(self.ctx.send.image, image_b64)

    async def video(self, path: Path) -> bool:
        return await self._send(self.ctx.send.custom, "video", {"url": path.resolve().as_uri()})

    async def file(self, path: Path, name: str | None) -> bool:
        data = {"url": path.resolve().as_uri(), "name": name or path.name}
        return await self._send(self.ctx.send.custom, "file", data)

    async def send_nodes(self, nodes: list[str | Path], *, forward_as: str | None) -> bool:
        """按原顺序发送文字和图片。合并失败时复用已经编码的图片。"""
        encoded: dict[Path, str] = {}
        if forward_as and len(nodes) > 1:
            messages = []
            for node in nodes:
                if isinstance(node, Path):
                    encoded[node] = await asyncio.to_thread(_image_base64, node)
                    segment = {"type": "image", "content": encoded[node]}
                else:
                    segment = {"type": "text", "content": node}
                messages.append({"user_id": forward_as, "nickname": "麦麦解析", "segments": [segment]})
            if await self._send(self.ctx.send.forward, messages):
                return True
            self.ctx.logger.warning("合并转发失败，改用 MaiBot 逐条发送")

        for node in nodes:
            if isinstance(node, Path):
                image_b64 = encoded.get(node) or await asyncio.to_thread(_image_base64, node)
                sent = await self.image(image_b64)
            else:
                sent = await self.text(node)
            if not sent:
                return False
        return True
