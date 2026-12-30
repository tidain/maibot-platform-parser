"""Parse Xiaoheihe posts and game pages."""

import re
from http.cookies import CookieError, SimpleCookie
from typing import Any, ClassVar
from urllib.parse import urlparse

from ...config import PluginConfig
from ...constants import COMMON_HEADER, IOS_HEADER
from ...downloaders import AiohttpDownloader, YtDlpDownloader
from ...exception import (
    ContentUnavailableError,
    LoginRequiredError,
    ParseException,
    VerificationRequiredError,
)
from ...models import (
    Author,
    Content,
    ImageContent,
    Platform,
    SendGroup,
    TextContent,
    VideoContent,
)
from ...utils.live_photo import live_photo
from ..base import BaseParser, handle
from . import game, post
from .constants import API_BASE_URL
from .login import XiaoheiheLogin
from .signature import sign_path


class XiaoheiheParser(BaseParser):
    """小黑盒解析器"""

    platform: ClassVar[Platform] = Platform(name="xiaoheihe", display_name="小黑盒")
    BASE_URL: ClassVar[str] = "https://www.xiaoheihe.cn"

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.headers = COMMON_HEADER.copy()
        self.mycfg = config.parser.xiaoheihe
        self.headers.update(
            {
                "accept": "application/json, text/plain, */*",
                "referer": f"{self.BASE_URL}/",
                "origin": self.BASE_URL,
            }
        )
        self.login = XiaoheiheLogin(config, self.headers)
        self.login_flow = self.login.run
        self.check_login = self.login.check
        self.downloader = AiohttpDownloader(
            config, headers=self.headers, proxy=self.proxy
        )
        self._resources.push_async_callback(self.downloader.close)
        self.ytdlp = YtDlpDownloader(
            config, headers=self.headers, proxy=self.proxy or None
        )

    @property
    def _cookie_headers(self) -> dict[str, str]:
        """Read the current Cookie header for authenticated API requests."""
        cookies = self.cfg.get_cookies(self.platform.name).strip()
        if cookies[:7].casefold() == "cookie:":
            cookies = cookies[7:].strip()
        if "\r" in cookies or "\n" in cookies:
            raise LoginRequiredError("小黑盒 Cookie 格式无效")
        return {"cookie": cookies} if cookies else {}

    @handle(
        "xiaoheihe.cn/app/bbs/link",
        r"xiaoheihe\.cn/app/bbs/link/(?P<link_id>[0-9a-z]+)",
    )
    async def _parse_bbs_web(self, searched: re.Match[str]):
        return await self._parse_bbs_by_link_id(searched.group("link_id"))

    @handle(
        "xiaoheihe.cn/bbs/post_share",
        r"(?<![\w.@/-])(?:https?://)?(?:www\.)?xiaoheihe\.cn/bbs/post_share"
        r"\?(?:[^&#\s<>\"']*&)*?link_id=(?P<link_id>[0-9A-Za-z]+)"
        r"(?=$|[&#\s<>\"')\]，。！？])",
    )
    @handle(
        "api.xiaoheihe.cn/v3/bbs/app/api/web/share",
        r"(?<![\w.@/-])(?:https?://)?api\.xiaoheihe\.cn/v3/bbs/app/api/web/share"
        r"\?(?:[^&#\s<>\"']*&)*?(?:amp;)?link_id=(?P<link_id>[0-9A-Za-z]+)",
    )
    async def _parse_bbs_share(self, searched: re.Match[str]):
        return await self._parse_bbs_by_link_id(searched.group("link_id"))

    @handle(
        "api.xiaoheihe.cn/game/share_game_detail",
        r"api\.xiaoheihe\.cn/game/share_game_detail\?[A-Za-z0-9._%&+=/#@?;-]*appid=(?P<appid>[0-9a-z]+)[A-Za-z0-9._%&+=/#@?;-]*game_type=(?P<game_type>[a-z]+)",
    )
    async def _parse_game_share(self, searched: re.Match[str]):
        return await self._parse_game_by_appid(
            searched.group("appid"), searched.group("game_type")
        )

    @handle(
        "xiaoheihe.cn/app/topic/game",
        r"xiaoheihe\.cn/app/topic/game/(?P<game_type>[a-z]+)/(?P<appid>[0-9a-z]+)",
    )
    async def _parse_game_web(self, searched: re.Match[str]):
        return await self._parse_game_by_appid(
            searched.group("appid"), searched.group("game_type")
        )

    async def _parse_bbs_by_link_id(self, link_id: str):
        payload = await self._fetch_link_tree(link_id)
        link = self._extract_link(payload)

        title = post.clean_text(str(link.get("title") or "")) or None
        final_url = f"{self.BASE_URL}/app/bbs/link/{link_id}"
        author = self._build_author(link)

        segments = post.parse_body_segments(
            link.get("text"),
            use_original_image=getattr(self.mycfg, "use_original_image", None)
            is not False,
        )
        body_text = "\n\n".join(
            segment.value for segment in segments if segment.kind == "text"
        ).strip()
        image_urls = [segment.value for segment in segments if segment.kind == "image"]
        video_content = self._build_video_content(link)
        show_body_text = bool(getattr(self.mycfg, "show_body_text", False))

        # 构建发送内容
        # 注意：旧配置缺少这些字段时，ConfigNode 会返回 None 而非触发 getattr 默认值，
        # 因此仅将显式的 False 视为关闭，None（未配置）按默认开启处理。
        mixed_layout = getattr(self.mycfg, "mixed_layout", None) is not False
        contents: list[Content] = []
        trailing_text: list[TextContent] = []
        for segment in segments:
            if segment.kind == "image":
                preview = ImageContent(
                    self.downloader.download(segment.value, default_suffix=".jpg")
                )
                contents.append(
                    live_photo(self.downloader, segment.clip_url, preview)
                    if segment.clip_url
                    else preview
                )
            elif show_body_text:
                text_items = contents if mixed_layout else trailing_text
                text_items.append(TextContent(segment.value))
        if video_content is not None:
            contents.append(video_content)
        contents.extend(trailing_text)

        send_groups: list[SendGroup] = []
        primary_contents = [
            cont for cont in contents if not isinstance(cont, VideoContent)
        ]
        video_contents = [cont for cont in contents if isinstance(cont, VideoContent)]
        if primary_contents:
            send_groups.append(SendGroup(contents=primary_contents, render_card=True))
        for content in video_contents:
            send_groups.append(SendGroup(contents=[content]))

        info_parts: list[str] = []
        if image_urls:
            info_parts.append(f"正文图片 {len(image_urls)} 张")
        if video_content is not None:
            info_parts.append("正文视频 1 个")

        return self.result(
            title=title or "",
            text="" if show_body_text else body_text,
            url=final_url,
            author=author,
            contents=contents,
            send_groups=send_groups,
            extra={
                "info": "，".join(info_parts) if info_parts else None,
                "body_image_urls": image_urls,
                "source_kind": "xiaoheihe_link_tree",
                "has_video": bool(link.get("has_video")),
                "video_url": link.get("video_url"),
            },
        )

    async def _parse_game_by_appid(self, appid: str, game_type: str):
        appid = appid.strip()
        if not appid:
            raise ParseException("无效的小黑盒游戏 appid")

        web_url = self._canonical_game_web_url(appid, game_type)
        cookie_headers = self._cookie_headers
        async with self.session.get(
            web_url,
            headers={**self.headers, **cookie_headers},
            allow_redirects=not cookie_headers,
        ) as response:
            html_text = await response.text()
        game_root = game.extract_game_root(html_text, appid)

        steam_appid = game.pick_steam_appid(game_root, appid)
        intro_root = await self._fetch_game_intro(steam_appid) if steam_appid else {}

        title = game.build_game_title(game_root)
        desc = game.build_game_desc(html_text, game_root, intro_root)
        image_urls = game.extract_game_images(game_root, html_text)
        video_entries = game.extract_game_videos(
            game_root,
            html_text,
            video_send_mode=getattr(self.mycfg, "video_send_mode", "first"),
        )

        show_body_text = bool(getattr(self.mycfg, "show_body_text", False))
        text_content = TextContent(desc) if show_body_text and desc else None

        contents: list[Content] = []
        if image_urls:
            contents.extend(
                [
                    ImageContent(self.downloader.download(url, default_suffix=".jpg"))
                    for url in image_urls
                ]
            )
        for video_url, video_cover in video_entries:
            contents.append(self._build_video_content_from_url(video_url, video_cover))
        if text_content is not None:
            contents.append(text_content)

        send_groups: list[SendGroup] = []
        primary_contents = [
            cont for cont in contents if not isinstance(cont, VideoContent)
        ]
        video_contents = [cont for cont in contents if isinstance(cont, VideoContent)]
        if primary_contents:
            send_groups.append(SendGroup(contents=primary_contents, render_card=True))
        for content in video_contents:
            send_groups.append(SendGroup(contents=[content]))

        info_parts: list[str] = []
        if image_urls:
            info_parts.append(f"游戏图片 {len(image_urls)} 张")
        if video_entries:
            info_parts.append(f"游戏视频 {len(video_entries)} 个")

        return self.result(
            title=title,
            text="" if show_body_text else desc,
            url=web_url,
            contents=contents,
            send_groups=send_groups,
            extra={
                "info": "，".join(info_parts) if info_parts else None,
                "body_image_urls": image_urls,
                "source_kind": "xiaoheihe_game_page",
                "game_appid": appid,
                "steam_appid": steam_appid,
                "game_type": game_type,
                "video_url": video_entries[0][0] if video_entries else None,
                "video_urls": [item[0] for item in video_entries],
            },
        )

    @classmethod
    def _canonical_game_web_url(cls, appid: str, game_type: str) -> str:
        return (
            f"{cls.BASE_URL}/app/topic/game/{game_type.strip().lower() or 'pc'}/{appid}"
        )

    async def _fetch_game_intro(self, steam_appid: int) -> dict[str, Any]:
        cookie_headers = self._cookie_headers
        async with self.session.get(
            f"{API_BASE_URL}/game/game_introduction/",
            params={"steam_appid": steam_appid, "return_json": 1},
            headers={**self.headers, **cookie_headers},
            allow_redirects=not cookie_headers,
        ) as response:
            try:
                payload = await response.json(content_type=None)
            except ValueError as exc:
                raise ParseException("小黑盒游戏简介接口返回非 JSON") from exc
        if not isinstance(payload, dict) or payload.get("status") != "ok":
            return {}
        result = payload.get("result")
        return result if isinstance(result, dict) else {}

    async def _fetch_link_tree(self, link_id: str) -> dict[str, Any]:
        """使用移动分享页的公开帖子视图，只传帖子 ID，不转发分享跟踪参数。"""
        path = "/bbs/app/link/tree"
        cookie_headers = self._cookie_headers
        params = {
            "version": "999.0.4",
            "link_id": link_id,
            "is_share": "1",
            "offset": "0",
            "limit": "3",
            "use_concept_type": "",
            "x_app": "heybox_website",
            "web_version": "2.5",
            "app": "heybox",
            "os_type": "web",
            "x_client_type": "weboutapp",
            "x_os_type": "iOS",
            **sign_path(path),
        }
        if cookie_headers:
            try:
                cookies = SimpleCookie(cookie_headers["cookie"])
            except CookieError:
                raise LoginRequiredError("小黑盒 Cookie 格式无效") from None
            if "heybox_id" in cookies:
                params["heybox_id"] = cookies["heybox_id"].value

        async with self.session.get(
            f"{API_BASE_URL}{path}",
            params=params,
            headers={
                **self.headers,
                **IOS_HEADER,
                "referer": f"{self.BASE_URL}/bbs/post_share?link_id={link_id}",
                **cookie_headers,
            },
            allow_redirects=False,
        ) as response:
            if response.status == 401:
                raise LoginRequiredError("请管理员私聊发送「登录小黑盒」或更新小黑盒 Cookie")
            try:
                payload = await response.json(content_type=None)
            except ValueError as exc:
                raise ParseException("小黑盒 link/tree 接口返回非 JSON") from exc
        if not isinstance(payload, dict):
            raise ParseException("小黑盒 link/tree 接口返回的数据格式无效")
        status = payload.get("status")
        if status == "show_captcha":
            raise VerificationRequiredError(
                "小黑盒要求人机验证，请在小黑盒网页完成验证后更新 Cookie，或请管理员私聊发送「登录小黑盒」"
            )
        if status != "ok":
            message = payload.get("msg")
            if isinstance(message, str) and "私密内容" in message:
                raise ContentUnavailableError(message)
            if isinstance(message, str) and message.strip() and message.strip() != "failed":
                raise ContentUnavailableError(f"小黑盒帖子不可访问：{message.strip()}")
            raise ContentUnavailableError(
                "小黑盒帖子不可访问：链接可能已失效，或该帖子需要配置小黑盒 Cookie 才能查看"
            )
        result = payload.get("result")
        if not isinstance(result, dict):
            raise ParseException("小黑盒 link/tree 结果为空")
        return result

    def _extract_link(self, payload: dict[str, Any]) -> dict[str, Any]:
        link = payload.get("link")
        if not isinstance(link, dict):
            raise ParseException("小黑盒 link/tree 缺少 link 节点")
        return link

    def _build_author(self, link: dict[str, Any]):
        user = link.get("user") or {}
        if not isinstance(user, dict):
            return None
        name = post.clean_text(str(user.get("username") or user.get("nickname") or ""))
        if not name:
            return None
        avatar = str(user.get("avatar") or "") or None
        desc_parts: list[str] = []
        desc = post.clean_text(str(link.get("description") or ""))
        if desc:
            desc_parts.append(desc)
        return Author(
            name,
            avatar=self.downloader.download(avatar, default_suffix=".jpg")
            if avatar
            else None,
            description=" · ".join(desc_parts),
        )

    def _build_video_content(self, link: dict[str, Any]):
        if not link.get("has_video"):
            return None
        video_url = str(link.get("video_url") or "").strip()
        if not video_url:
            return None
        return self._build_video_content_from_url(video_url, None)

    def _build_video_content_from_url(
        self, video_url: str, cover_url: str | None = None
    ):
        parsed = urlparse(video_url)
        path = (parsed.path or "").lower()
        is_playlist = path.endswith(".m3u8")
        if is_playlist:
            source = self.ytdlp.download_video_relaxed(video_url)
            source.url = video_url
        else:
            source = self.downloader.download(video_url, default_suffix=".mp4")
        return VideoContent(
            source,
            cover=self.downloader.download(cover_url, default_suffix=".jpg")
            if cover_url
            else None,
            format="mp4" if is_playlist else "",
        )
