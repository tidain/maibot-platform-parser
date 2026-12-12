import json
import re
from typing import Any, ClassVar

from msgspec import Struct, convert, field

import logging

logger = logging.getLogger("plugin.multi_platform_parser.v2")

from ...config import PluginConfig
from ...constants import COMMON_HEADER, IOS_HEADER
from ...downloaders import AiohttpDownloader
from ...exception import ContentUnavailableError
from ...models import Author, Content, ImageContent, VideoContent
from ...utils.cookie import CookieJar
from ...utils.live_photo import live_photo
from ...utils.url import is_trusted_https_url
from ..base import BaseParser, ParseException, Platform, handle


class XiaohongshuParser(BaseParser):
    """小红书解析器"""

    platform: ClassVar[Platform] = Platform(name="xiaohongshu", display_name="小红书")
    BASE_URL: ClassVar[str] = "https://www.xiaohongshu.com"
    VIDEO_CODECS: ClassVar[dict[str, str]] = {"AVC": "h264", "HEV": "h265"}
    MEDIA_DOMAINS = ("xiaohongshu.com", "xhscdn.com")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.headers = COMMON_HEADER.copy()
        self.ios_headers = IOS_HEADER.copy()
        self.mycfg = config.parser.xiaohongshu
        codec_list = getattr(self.mycfg, "video_codec_list", None)
        preferred = []
        if isinstance(codec_list, list):
            for codec in codec_list:
                if stream_key := self.VIDEO_CODECS.get(str(codec).strip().upper()):
                    preferred.append(stream_key)
        self.video_codecs = tuple(
            dict.fromkeys([*preferred, "h264", "h265", "av1", "h266"])
        )
        self.headers.update(
            {
                "accept": (
                    "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
                    "image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"
                )
            }
        )
        self.ios_headers.update(
            {
                "origin": self.BASE_URL,
                "x-requested-with": "XMLHttpRequest",
                "sec-fetch-site": "same-origin",
                "sec-fetch-mode": "cors",
                "sec-fetch-dest": "empty",
            }
        )
        self.cookiejar = CookieJar(config, self.mycfg, domain="xiaohongshu.com")
        self.downloader = AiohttpDownloader(
            config, headers=self.headers, proxy=self.proxy
        )
        self._resources.push_async_callback(self.downloader.close)

    @handle("xhslink.com", r"xhslink\.com/[A-Za-z0-9._?%&+=/#@-]+")
    @handle("xhslink.cn", r"xhslink\.cn/[A-Za-z0-9._?%&+=/#@-]+")
    async def _parse_short_link(self, searched: re.Match[str]):
        url = f"https://{searched.group(0)}"
        return await self.parse_with_redirect(url, self.ios_headers)

    # https://www.xiaohongshu.com/discovery/item/68e8e3fa00000000030342ec?app_platform=android&ignoreEngage=true&app_version=9.6.0&share_from_user_hidden=true&xsec_source=app_share&type=normal&xsec_token=CBW9rwIV2qhcCD-JsQAOSHd2tTW9jXAtzqlgVXp6c52Sw%3D&author_share=1&xhsshare=QQ&shareRedId=ODs3RUk5ND42NzUyOTgwNjY3OTo8S0tK&apptime=1761372823&share_id=3b61945239ac403db86bea84a4f15124&share_channel=qq
    @handle(
        "xiaohongshu.com",
        r"(?<![\w.@/-])(?:https?://)?(?:www\.)?xiaohongshu\.com/"
        r"(?:explore|search_result|discovery/item)/"
        r"(?P<query>(?P<note_id>[0-9a-zA-Z]+)\?[A-Za-z0-9._%&+=/#@-]+)",
    )
    async def _parse_common(self, searched: re.Match[str]):
        query, note_id = searched.group("query", "note_id")

        try:
            return await self.parse_explore(f"{self.BASE_URL}/explore/{query}", note_id)
        except Exception as e:
            logger.warning(
                f"parse_explore failed, error: {e}, fallback to parse_discovery"
            )
            try:
                return await self.parse_discovery(
                    f"{self.BASE_URL}/discovery/item/{query}"
                )
            except Exception as fallback_error:
                logger.warning(f"parse_discovery failed, error: {fallback_error}")
                raise ParseException(
                    "小红书笔记解析失败：链接可能已失效，或该笔记需要配置小红书 Cookie 后才能访问"
                ) from fallback_error

    async def parse_explore(self, url: str, note_id: str):
        headers = self.headers.copy()
        if cookie := self.cookiejar.get_cookie_header_for_url(url):
            headers["Cookie"] = cookie
        async with self.session.get(
            url, headers=headers, allow_redirects=not cookie
        ) as resp:
            html = await resp.text()
            logger.debug(f"url: {resp.url} | status: {resp.status}")

        json_obj = self._extract_initial_state_json(html)

        note_data = (
            json_obj.get("note", {})
            .get("noteDetailMap", {})
            .get(note_id, {})
            .get("note", {})
        )
        if not note_data:
            raise ParseException("can't find note detail in json_obj")

        class User(Struct):
            nickname: str
            avatar: str

        class NoteDetail(Struct):
            type: str
            title: str
            desc: str
            user: User
            imageList: list[NoteImage] = field(default_factory=list)
            video: Video | None = None

            @property
            def nickname(self) -> str:
                return self.user.nickname

            @property
            def avatar_url(self) -> str:
                return self.user.avatar

        note_detail = convert(note_data, type=NoteDetail)

        contents = []
        # 添加视频内容
        if (
            note_detail.type == "video"
            and (video := note_detail.video)
            and (video_format := video.select_format(self.video_codecs))
            and video_format.masterUrl
        ):
            # 使用第一张图片作为封面
            cover_url = (
                note_detail.imageList[0].still_url if note_detail.imageList else None
            )
            contents.append(
                VideoContent(
                    self.downloader.download(
                        video_format.masterUrl, default_suffix=".mp4"
                    ),
                    cover=self.downloader.download(cover_url, default_suffix=".jpg")
                    if cover_url
                    else None,
                    title=note_detail.title,
                    dimensions=video_format.dimensions,
                    size=max(video_format.size or 0, 0),
                )
            )

        # 添加图片内容
        else:
            contents.extend(self._build_gallery(note_detail.imageList))

        # 构建作者
        author = Author(
            note_detail.nickname,
            avatar=self.downloader.download(
                note_detail.avatar_url, default_suffix=".jpg"
            )
            if note_detail.avatar_url
            else None,
        )

        return self.result(
            title=note_detail.title,
            text=note_detail.desc,
            author=author,
            contents=contents,
            url=url,
        )

    async def parse_discovery(self, url: str):
        headers = self.ios_headers.copy()
        if cookie := self.cookiejar.get_cookie_header_for_url(url):
            headers["Cookie"] = cookie
        async with self.session.get(
            url,
            headers=headers,
            allow_redirects=not cookie,
        ) as resp:
            html = await resp.text()

        json_obj = self._extract_initial_state_json(html)
        note_data = json_obj.get("noteData")
        if not note_data:
            raise ParseException("can't find noteData in json_obj")
        preload_data = note_data.get("normalNotePreloadData", {})
        note_data = note_data.get("data", {}).get("noteData", {})
        if not note_data:
            raise ParseException("can't find noteData in noteData.data")

        class User(Struct):
            nickName: str
            avatar: str

        class NoteData(Struct):
            type: str
            title: str
            desc: str
            user: User
            time: int
            lastUpdateTime: int
            imageList: list[NoteImage] = field(default_factory=list)
            video: Video | None = None

            @property
            def image_urls(self) -> list[str]:
                return [item.still_url for item in self.imageList]

        class NormalNotePreloadData(Struct):
            title: str
            desc: str
            imagesList: list[NoteImage] = field(default_factory=list)

            @property
            def image_urls(self) -> list[str]:
                return [item.urlSizeLarge or item.still_url for item in self.imagesList]

        note_data = convert(note_data, type=NoteData)

        contents = []
        if (
            note_data.type == "video"
            and (video := note_data.video)
            and (video_format := video.select_format(self.video_codecs))
            and video_format.masterUrl
        ):
            if preload_data:
                preload_data = convert(preload_data, type=NormalNotePreloadData)
                img_urls = preload_data.image_urls
            else:
                img_urls = note_data.image_urls
            cover_url = img_urls[0] if img_urls else None
            contents.append(
                VideoContent(
                    self.downloader.download(
                        video_format.masterUrl, default_suffix=".mp4"
                    ),
                    cover=self.downloader.download(cover_url, default_suffix=".jpg")
                    if cover_url
                    else None,
                    title=note_data.title,
                    dimensions=video_format.dimensions,
                    size=max(video_format.size or 0, 0),
                )
            )
        else:
            contents.extend(self._build_gallery(note_data.imageList))

        return self.result(
            title=note_data.title,
            author=Author(
                note_data.user.nickName,
                avatar=self.downloader.download(
                    note_data.user.avatar, default_suffix=".jpg"
                )
                if note_data.user.avatar
                else None,
            ),
            contents=contents,
            text=note_data.desc,
            timestamp=note_data.time // 1000,
            url=url,
        )

    def _build_gallery(self, images: list["NoteImage"]) -> list[Content]:
        """Pair live clips with stills and retain the original gallery order."""
        contents: list[Content] = []
        for image in images:
            preview = (
                ImageContent(
                    self.downloader.download(image.still_url, default_suffix=".jpg"),
                    dimensions=image.dimensions,
                )
                if image.still_url
                else None
            )
            if image.livePhoto and image.stream:
                urls = tuple(
                    dict.fromkeys(
                        url
                        for codec in self.video_codecs
                        for variant in getattr(image.stream, codec) or ()
                        for source in (variant.masterUrl, *(variant.backupUrls or ()))
                        if source
                        and is_trusted_https_url(
                            url := re.sub(r"^(?:http:)?//", "https://", source),
                            self.MEDIA_DOMAINS,
                        )
                    )
                )
                if urls:
                    contents.append(
                        live_photo(
                            self.downloader, urls[0], preview, backup_urls=urls[1:]
                        )
                    )
                    continue
            if preview is not None:
                contents.append(preview)
        return contents

    def _extract_initial_state_json(self, html: str) -> dict[str, Any]:
        pattern = r"window\.__INITIAL_STATE__=(.*?)</script>"
        matched = re.search(pattern, html)
        if not matched:
            raise ContentUnavailableError("小红书分享链接失效或内容已删除")

        json_str = matched.group(1).replace("undefined", "null")
        return json.loads(json_str)


class VideoFormat(Struct):
    masterUrl: str | None = None
    backupUrls: list[str] | None = None
    width: int | None = None
    height: int | None = None
    size: int | None = None

    @property
    def dimensions(self) -> tuple[int, int] | None:
        if self.width and self.height and min(self.width, self.height) > 0:
            return self.width, self.height
        return None


class Stream(Struct):
    h264: list[VideoFormat] | None = None
    h265: list[VideoFormat] | None = None
    av1: list[VideoFormat] | None = None
    h266: list[VideoFormat] | None = None


class NoteImage(Struct):
    urlDefault: str | None = None
    url: str | None = None
    urlSizeLarge: str | None = None
    fileId: str | None = None
    width: int | None = None
    height: int | None = None
    livePhoto: bool | None = None
    stream: Stream | None = None

    @property
    def still_url(self) -> str:
        """Return the still provided by the page or derived from its file ID."""
        if url := self.urlDefault or self.url or self.urlSizeLarge:
            return url
        if self.fileId and re.fullmatch(r"[A-Za-z0-9_/-]+", self.fileId):
            return f"https://ci.xiaohongshu.com/{self.fileId}?imageView2/2/w/2160/format/jpg"
        return ""

    @property
    def dimensions(self) -> tuple[int, int] | None:
        """Return the still dimensions when both are available."""
        if self.width and self.height and min(self.width, self.height) > 0:
            return self.width, self.height
        return None


class Media(Struct):
    stream: Stream


class Video(Struct):
    media: Media

    def select_format(self, codecs: tuple[str, ...]) -> VideoFormat | None:
        """Select the first stream with a URL in codec preference order.

        Args:
            codecs: Stream keys in descending order of preference.

        Returns:
            The first usable format, or None when no stream has a URL.
        """
        for codec in codecs:
            for stream in getattr(self.media.stream, codec) or ():
                if stream.masterUrl:
                    return stream
        return None
