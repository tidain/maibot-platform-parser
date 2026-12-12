"""Parse Xiaoheihe posts and game pages."""

import re
from http.cookies import CookieError, SimpleCookie
from typing import Any, ClassVar
from urllib.parse import urlparse

from ...config import PluginConfig
from ...constants import COMMON_HEADER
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
from .constants import API_BASE_URL, V4_DATA, V4_EP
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
            raise LoginRequiredError("Invalid Xiaoheihe Cookie header")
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
        r"api\.xiaoheihe\.cn/v3/bbs/app/api/web/share\?[A-Za-z0-9._%&+=/#@?;-]*link_id=(?P<link_id>[0-9a-z]+)",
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
        cookie_headers = self._cookie_headers
        request_ctx = await self._build_request_context(
            cookie_headers.get("cookie", "")
        )
        payload = await self._fetch_link_tree(link_id, request_ctx, cookie_headers)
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

    async def _build_request_context(self, cookie_header: str) -> dict[str, str]:
        """Resolve the account and device details for a post request.

        Args:
            cookie_header: Cookie header captured when the parse started.

        Returns:
            The account ID, device ID, and device token for the request.
        """
        try:
            cookies = SimpleCookie(cookie_header)
        except CookieError:
            raise LoginRequiredError("Invalid Xiaoheihe Cookie header") from None
        token_cookie = cookies.get("x_xhh_tokenid")
        token = token_cookie.value if token_cookie else None
        device_id = None
        if token and token.startswith("B"):
            device_id = token[1:]

        if not token:
            token, device_id = await self._fetch_xhh_tokenid()

        if not token:
            raise ParseException("获取小黑盒 x_xhh_tokenid 失败")

        return {
            "x_xhh_tokenid": token,
            "device_id": device_id or "",
            "heybox_id": cookies["heybox_id"].value if "heybox_id" in cookies else "",
        }

    @classmethod
    def _canonical_game_web_url(cls, appid: str, game_type: str) -> str:
        return (
            f"{cls.BASE_URL}/app/topic/game/{game_type.strip().lower() or 'pc'}/{appid}"
        )

    async def _fetch_xhh_tokenid(self) -> tuple[str, str | None]:
        device_id = await self._fetch_device_id()
        if not device_id:
            raise ParseException("小黑盒 deviceprofile 未返回 deviceId")
        return f"B{device_id}", device_id

    async def _fetch_device_id(self) -> str | None:
        request_body = {
            "appId": "heybox_website",
            "organization": "0yD85BjYvGFAvHaSQ1mc",
            "ep": V4_EP,
            "data": V4_DATA,
            "os": "web",
            "encode": 5,
            "compress": 2,
        }
        async with self.session.post(
            "https://fp-it.portal101.cn/deviceprofile/v4",
            json=request_body,
            headers=self.headers,
        ) as response:
            try:
                # This endpoint serves JSON as text/plain.
                payload = await response.json(content_type=None)
            except ValueError as exc:
                raise ParseException("小黑盒 deviceprofile 接口返回非 JSON") from exc
        detail = payload.get("detail") if isinstance(payload, dict) else None
        device_id = detail.get("deviceId") if isinstance(detail, dict) else None
        return str(device_id) if device_id else None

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

    async def _fetch_link_tree(
        self, link_id: str, request_ctx: dict[str, str], cookie_headers: dict[str, str]
    ) -> dict[str, Any]:
        sig = sign_path("/bbs/app/link/tree")
        params = {
            "os_type": "web",
            "app": "heybox",
            "client_type": "web",
            "version": "999.0.4",
            "web_version": "2.5",
            "x_client_type": "web",
            "x_app": "heybox_website",
            "heybox_id": request_ctx["heybox_id"],
            "x_os_type": "Windows",
            "device_info": "Chrome",
            "device_id": request_ctx.get("device_id", ""),
            "link_id": link_id,
            "owner_only": "1",
            **sig,
        }

        async with self.session.get(
            f"{API_BASE_URL}/bbs/app/link/tree",
            params=params,
            cookies={"x_xhh_tokenid": request_ctx["x_xhh_tokenid"]},
            headers={**self.headers, **cookie_headers},
            allow_redirects=not cookie_headers,
        ) as response:
            if response.status == 401:
                raise LoginRequiredError("Xiaoheihe requires valid Cookie credentials")
            try:
                payload = await response.json(content_type=None)
            except ValueError as exc:
                raise ParseException("小黑盒 link/tree 接口返回非 JSON") from exc
        if not isinstance(payload, dict):
            raise ParseException("小黑盒 link/tree 接口返回的数据格式无效")
        status = payload.get("status")
        if status == "show_captcha":
            raise VerificationRequiredError("小黑盒要求完成验证码验证后才能访问帖子")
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
