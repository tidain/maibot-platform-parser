"""配置适配层：把移植版既有配置映射成上游 v2 解析器需要的结构。

上游 v2 的解析器只依赖少量配置属性（网络、目录、大小/时长限制、平台条目），
这里用一个轻量适配对象提供同名属性，避免把上游的 ConfigNode 体系整套搬入。
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any


class ParserItem:
    """单个平台解析器的配置条目。"""

    def __init__(
        self,
        name: str,
        *,
        enable: bool = True,
        use_proxy: bool = False,
        cookies: str = "",
        **extra: Any,
    ) -> None:
        self.name = name
        self.enable = enable
        self.use_proxy = use_proxy
        self.cookies = cookies
        for key, value in extra.items():
            setattr(self, key, value)

    def __getattr__(self, name: str) -> Any:
        """未显式声明的可选项统一返回 None，与上游行为一致。"""
        if name.startswith("__"):
            raise AttributeError(name)
        return None


class ParserConfig:
    """按平台名访问的解析器配置容器。"""

    def __init__(self, items: Iterable[ParserItem]) -> None:
        self._nodes: dict[str, ParserItem] = {}
        for item in items:
            self._nodes[item.name] = item
            setattr(self, item.name, item)

    def platforms(self) -> list[str]:
        return list(self._nodes.keys())

    def enabled_platforms(self) -> list[str]:
        return [name for name, item in self._nodes.items() if item.enable]


class NetworkConfig:
    """网络相关配置。"""

    def __init__(
        self,
        *,
        proxy: str | None,
        common_timeout: int,
        download_timeout: int,
        download_retry_times: int,
    ) -> None:
        self.proxy = proxy
        self.common_timeout = common_timeout
        self.download_timeout = download_timeout
        self.download_retry_times = download_retry_times


class SendConfig:
    """发送相关配置。"""

    def __init__(self, *, render_card: bool = True) -> None:
        self.render_card = render_card


class RulesConfig:
    """会话与资源规则。"""

    def __init__(
        self,
        *,
        debounce_interval: int = 120,
        source_max_size: int = 80,
        source_max_minute: int = 8,
    ) -> None:
        self.whitelist: list[str] = []
        self.blacklist: list[str] = []
        self.arbiter = False
        self.require_at_in_group = True
        self.enable_reply_parse = False
        self.debounce_interval = debounce_interval
        self.source_max_size = source_max_size
        self.source_max_minute = source_max_minute


class PluginConfig:
    """上游 v2 解析器与下载器共用的配置对象。"""

    def __init__(
        self,
        *,
        data_dir: Path,
        enabled_platforms: Iterable[str],
        use_proxy_platforms: Iterable[str] = (),
        cookies: dict[str, str] | None = None,
        proxy: str | None = None,
        cache_dir: Path | None = None,
        common_timeout: int = 30,
        download_timeout: int = 120,
        download_retry_times: int = 1,
        source_max_size: int = 80,
        source_max_minute: int = 8,
        debounce_interval: int = 120,
        render_card: bool = True,
        parser_extra: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.temp_dir = cache_dir or (data_dir / "cache")
        self.cookie_dir = data_dir / "cookies"
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.cookie_dir.mkdir(parents=True, exist_ok=True)

        self.max_size = source_max_size * 1024 * 1024
        self.max_duration = source_max_minute * 60

        self.network = NetworkConfig(
            proxy=proxy or None,
            common_timeout=common_timeout,
            download_timeout=download_timeout,
            download_retry_times=download_retry_times,
        )
        self.send = SendConfig(render_card=render_card)
        self.rules = RulesConfig(
            debounce_interval=debounce_interval,
            source_max_size=source_max_size,
            source_max_minute=source_max_minute,
        )

        cookie_map = {name: value for name, value in (cookies or {}).items() if value}
        enabled = set(enabled_platforms)
        proxy_platforms = set(use_proxy_platforms)
        extra_map = parser_extra or {}
        self.parser = ParserConfig(
            ParserItem(
                name,
                enable=name in enabled,
                use_proxy=name in proxy_platforms,
                cookies=cookie_map.get(name, ""),
                **extra_map.get(name, {}),
            )
            for name in enabled | proxy_platforms | set(extra_map) | set(cookie_map)
        )
        self._cookies = cookie_map

    def get_cookies(self, platform: str) -> str:
        """手填 Cookie 优先。每次读取扫码结果，让新登录的凭据立即生效。"""
        configured = self._cookies.get(platform, "").strip()
        if configured:
            return configured
        path = self.cookie_dir / f"{platform}_saved_cookies.txt"
        try:
            return path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            return ""
