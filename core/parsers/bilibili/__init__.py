import asyncio
from dataclasses import dataclass
from re import Match
from typing import ClassVar
from urllib.parse import urlparse

from bilibili_api import request_settings, select_client
from bilibili_api.opus import Opus
from bilibili_api.video import Video, VideoCodecs, VideoQuality
from msgspec import convert

import logging

logger = logging.getLogger("plugin.multi_platform_parser.core")

from ...config import PluginConfig
from ...data import ImageContent, MediaContent, Platform
from ...exception import (
    DownloadException,
    DurationLimitException,
    SizeLimitException,
)
from ..base import (
    BaseParser,
    Downloader,
    ParseException,
    handle,
)
from .login import BilibiliLogin

try:
    select_client("curl_cffi")
    request_settings.set("impersonate", "chrome131")
except Exception as e:
    raise ModuleNotFoundError(
        f"curl_cffi is required by bilibili parser but not installed: {e}"
    ) from e


@dataclass(frozen=True, slots=True)
class DownloadURLs:
    """视频与音频的下载地址，附带备用 CDN 地址"""

    video: str
    audio: str | None = None
    video_backups: tuple[str, ...] = ()
    audio_backups: tuple[str, ...] = ()


class BilibiliParser(BaseParser):
    # 平台信息
    platform: ClassVar[Platform] = Platform(name="bilibili", display_name="B站")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.mycfg = config.parser.bilibili
        self.headers.update(
            {
                "Referer": "https://www.bilibili.com/",
                "Origin": "https://www.bilibili.com",
            }
        )

        self.video_quality = getattr(
            VideoQuality, str(self.mycfg.video_quality).upper(), VideoQuality._720P
        )
        self.video_codecs = [
            getattr(VideoCodecs, str(self.mycfg.video_codecs).upper(), VideoCodecs.AVC)
        ]
        self.login = BilibiliLogin(config)

    @handle("b23.tv", r"b23\.tv/[A-Za-z\d\._?%&+\-=/#]+")
    @handle("bili2233", r"bili2233\.cn/[A-Za-z\d\._?%&+\-=/#]+")
    async def _parse_short_link(self, searched: Match[str]):
        """解析短链"""
        url = f"https://{searched.group(0)}"
        return await self.parse_with_redirect(url)

    @handle("BV", r"^(?P<bvid>BV[0-9a-zA-Z]{10})(?:\s)?(?P<page_num>\d{1,3})?$")
    @handle(
        "/BV",
        r"bilibili\.com(?:/video)?/(?P<bvid>BV[0-9a-zA-Z]{10})(?:/?\?(?:[^\s]*&)?p=(?P<page_num>\d{1,3}))?",
    )
    async def _parse_bv(self, searched: Match[str]):
        """解析视频信息"""
        bvid = str(searched.group("bvid"))
        page_num = int(searched.group("page_num") or 1)

        return await self.parse_video(bvid=bvid, page_num=page_num)

    @handle("bm", r"^bm(?P<bvid>BV[0-9a-zA-Z]{10})(?:\s(?P<page_num>\d{1,3}))?$")
    async def _parse_bv_bm(self, searched: Match[str]):
        bvid = searched.group("bvid")
        page = int(searched.group("page_num") or 1)
        urls = await self.extract_download_urls(bvid=bvid, page_index=page - 1)
        if not urls.audio:
            raise ParseException("未找到音频链接")
        audio = self.create_audio_content(urls.audio)
        return self.result(
            title=f"BiliBili_audio_{bvid}",
            contents=[audio],
            url=urls.audio,
        )

    @handle("av", r"^av(?P<avid>\d{6,})(?:\s)?(?P<page_num>\d{1,3})?$")
    @handle(
        "/av",
        r"bilibili\.com(?:/video)?/av(?P<avid>\d{6,})(?:/?\?(?:[^\s]*&)?p=(?P<page_num>\d{1,3}))?",
    )
    async def _parse_av(self, searched: Match[str]):
        """解析视频信息"""
        avid = int(searched.group("avid"))
        page_num = int(searched.group("page_num") or 1)

        return await self.parse_video(avid=avid, page_num=page_num)

    @handle(
        "bilibili.com/bangumi/play/",
        r"bilibili\.com/bangumi/play/(?P<kind>ep|ss)(?P<id>\d{1,20})",
    )
    async def _parse_bangumi(self, searched: Match[str]):
        """解析番剧/影视条目信息（仅预览，不下载正片）"""
        kind, content_id = searched.group("kind"), searched.group("id")
        url = f"https://www.bilibili.com/bangumi/play/{kind}{content_id}"
        parameter = "ep_id" if kind == "ep" else "season_id"
        async with self.session.get(
            "https://api.bilibili.com/pgc/view/web/season",
            params={parameter: content_id},
            headers={**self.headers, "Referer": url},
            allow_redirects=False,
        ) as resp:
            if resp.status >= 400:
                raise ParseException(f"番剧信息请求失败 {resp.status}")
            payload = await resp.json(content_type=None)

        data = (
            payload.get("result")
            if isinstance(payload, dict) and payload.get("code") == 0
            else None
        )
        if not isinstance(data, dict) or not data:
            raise ParseException("B站未返回番剧或影视信息")

        text = [str(data.get("evaluate") or "")]
        rating = data.get("rating")
        if isinstance(rating, dict) and rating.get("score") is not None:
            text.append(f"评分 {rating['score']}")
        latest = data.get("new_ep")
        if isinstance(latest, dict) and latest.get("desc"):
            text.append(str(latest["desc"]))
        if kind == "ep" and isinstance(data.get("episodes"), list):
            for episode in data["episodes"]:
                if isinstance(episode, dict) and str(episode.get("id")) == content_id:
                    if name := episode.get("long_title") or episode.get("title"):
                        text.append(f"当前分集 {name}")
                    break

        cover = data.get("cover")
        if isinstance(cover, str) and cover.startswith("//"):
            cover = f"https:{cover}"

        return self.result(
            url=url,
            title=str(data.get("season_title") or data.get("title") or "B站影视"),
            text="\n".join(filter(None, text)),
            contents=self.create_image_contents([cover])
            if isinstance(cover, str) and self._is_bili_cover(cover)
            else [],
        )

    @staticmethod
    def _is_bili_cover(url: str) -> bool:
        """只允许 B站图片域名，避免把任意地址当封面下载。"""
        hostname = urlparse(url).hostname or ""
        return hostname in {"i0.hdslb.com", "i1.hdslb.com", "i2.hdslb.com"}

    @handle("/dynamic/", r"bilibili\.com/dynamic/(?P<dynamic_id>\d+)")
    @handle("t.bili", r"t\.bilibili\.com/(?P<dynamic_id>\d+)")
    async def _parse_dynamic(self, searched: Match[str]):
        """解析动态信息"""
        dynamic_id = int(searched.group("dynamic_id"))
        return await self.parse_dynamic(dynamic_id)

    @handle("live.bili", r"live\.bilibili\.com/(?P<room_id>\d+)")
    async def _parse_live(self, searched: Match[str]):
        """解析直播信息"""
        room_id = int(searched.group("room_id"))
        return await self.parse_live(room_id)

    @handle("/favlist", r"favlist\?fid=(?P<fav_id>\d+)")
    async def _parse_favlist(self, searched: Match[str]):
        """解析收藏夹信息"""
        fav_id = int(searched.group("fav_id"))
        return await self.parse_favlist(fav_id)

    @handle("/read/", r"bilibili\.com/read/cv(?P<read_id>\d+)")
    async def _parse_read(self, searched: Match[str]):
        """解析专栏信息"""
        read_id = int(searched.group("read_id"))
        return await self.parse_read_with_opus(read_id)

    @handle("/opus/", r"bilibili\.com/opus/(?P<opus_id>\d+)")
    async def _parse_opus(self, searched: Match[str]):
        """解析图文动态信息"""
        opus_id = int(searched.group("opus_id"))
        return await self.parse_opus(opus_id)

    async def parse_video(
        self,
        *,
        bvid: str | None = None,
        avid: int | None = None,
        page_num: int = 1,
    ):
        """解析视频信息

        Args:
            bvid (str | None): bvid
            avid (int | None): avid
            page_num (int): 页码
        """

        from .video import AIConclusion, VideoInfo

        video = await self._get_video(bvid=bvid, avid=avid)
        # 转换为 msgspec struct
        video_info = convert(await video.get_info(), VideoInfo)
        # 获取简介
        text = f"简介: {video_info.desc}" if video_info.desc else None
        # up
        author = self.create_author(video_info.owner.name, video_info.owner.face)
        # 处理分 p
        page_info = video_info.extract_info_with_page(page_num)

        # 获取 AI 总结（默认提示）
        ai_summary = ""
        if self.login._credential:
            try:
                cid = await video.get_cid(page_info.index)
                ai_conclusion = await video.get_ai_conclusion(cid)
                ai_conclusion = convert(ai_conclusion, AIConclusion)
                ai_summary = ai_conclusion.summary
            except Exception:
                ai_summary = "哔哩哔哩 cookie 未配置或失效, 无法使用 AI 总结"

        url = f"https://bilibili.com/{video_info.bvid}"
        url += f"?p={page_info.index + 1}" if page_info.index > 0 else ""

        # 视频下载 task
        async def download_video():
            output_path = self.cfg.cache_dir / f"{video_info.bvid}-{page_num}.mp4"
            if output_path.exists():
                return output_path
            urls = await self.extract_download_urls(
                video=video, page_index=page_info.index
            )
            if page_info.duration > self.cfg.max_duration:
                raise DurationLimitException
            if urls.audio is not None and await self._exceeds_size_limit(
                urls.video, urls.audio
            ):
                raise SizeLimitException
            if urls.audio is not None:
                return await self.downloader.download_av_and_merge(
                    urls.video,
                    urls.audio,
                    output_path=output_path,
                    headers=self.headers,
                    proxy=self.proxy,
                    video_backups=urls.video_backups,
                    audio_backups=urls.audio_backups,
                )
            else:
                return await self.downloader.streamd(
                    urls.video,
                    file_name=output_path.name,
                    headers=self.headers,
                    proxy=self.proxy,
                    backup_urls=urls.video_backups,
                )

        video_task = asyncio.create_task(download_video())
        video_content = self.create_video_content(
            video_task,
            page_info.cover,
            page_info.duration,
        )

        return self.result(
            url=url,
            title=page_info.title,
            timestamp=page_info.timestamp,
            text=text,
            author=author,
            contents=[video_content],
            extra={"info": ai_summary},
        )

    async def parse_dynamic(self, dynamic_id: int):
        """解析动态信息

        Args:
            url (str): 动态链接
        """
        from bilibili_api.dynamic import Dynamic

        from .dynamic import DynamicData

        dynamic_ = Dynamic(dynamic_id, await self.login.credential)

        dynamic_info = convert(await dynamic_.get_info(), DynamicData).item
        author = self.create_author(dynamic_info.name, dynamic_info.avatar)

        # 下载图片
        contents: list[MediaContent] = []
        for image_url in dynamic_info.image_urls:
            img_task = self.downloader.download_img(
                image_url, headers=self.headers, proxy=self.proxy
            )
            contents.append(ImageContent(img_task))

        return self.result(
            title=dynamic_info.title,
            text=dynamic_info.text,
            timestamp=dynamic_info.timestamp,
            author=author,
            contents=contents,
        )

    async def parse_opus(self, opus_id: int):
        """解析图文动态信息

        Args:
            opus_id (int): 图文动态 id
        """
        opus = Opus(opus_id, await self.login.credential)
        return await self._parse_opus_obj(opus)

    async def parse_read_with_opus(self, read_id: int):
        """解析专栏信息, 使用 Opus 接口
        Args:
            read_id (int): 专栏 id
        """
        from bilibili_api.article import Article

        article = Article(read_id)
        return await self._parse_opus_obj(await article.turn_to_opus())

    async def _parse_opus_obj(self, bili_opus: Opus):
        """解析图文动态信息
        Args:
            opus_id (int): 图文动态 id
        Returns:
            ParseResult: 解析结果
        """
        from .opus import ImageNode, OpusItem, TextNode

        opus_info = await bili_opus.get_info()
        if not isinstance(opus_info, dict):
            raise ParseException("获取图文动态信息失败")
        # 转换为结构体
        opus_data = convert(opus_info, OpusItem)
        logger.debug(f"opus_data: {opus_data}")
        author = self.create_author(*opus_data.name_avatar)
        # 按顺序处理图文内容（参考 parse_read 的逻辑）
        contents: list[MediaContent] = []
        current_text = ""
        for node in opus_data.gen_text_img():
            if isinstance(node, ImageNode):
                contents.append(
                    self.create_graphics_content(
                        node.url, current_text.strip(), node.alt
                    )
                )
                current_text = ""
            elif isinstance(node, TextNode):
                current_text += node.text
        return self.result(
            title=opus_data.title,
            author=author,
            timestamp=opus_data.timestamp,
            contents=contents,
            text=current_text.strip(),
        )

    async def parse_live(self, room_id: int):
        """解析直播信息

        Args:
            room_id (int): 直播 id

        Returns:
            ParseResult: 解析结果
        """
        from bilibili_api.live import LiveRoom

        from .live import RoomData

        room = LiveRoom(room_display_id=room_id, credential=await self.login.credential)
        info_dict = await room.get_room_info()

        room_data = convert(info_dict, RoomData)
        contents: list[MediaContent] = []
        # 下载封面
        if cover := room_data.cover:
            cover_task = self.downloader.download_img(
                cover, headers=self.headers, proxy=self.proxy
            )
            contents.append(ImageContent(cover_task))

        # 下载关键帧
        if keyframe := room_data.keyframe:
            keyframe_task = self.downloader.download_img(
                keyframe, headers=self.headers, proxy=self.proxy
            )
            contents.append(ImageContent(keyframe_task))

        author = self.create_author(room_data.name, room_data.avatar)

        url = f"https://www.bilibili.com/blackboard/live/live-activity-player.html?enterTheRoom=0&cid={room_id}"
        return self.result(
            url=url,
            title=room_data.title,
            text=room_data.detail,
            contents=contents,
            author=author,
        )

    async def parse_favlist(self, fav_id: int):
        """解析收藏夹信息

        Args:
            fav_id (int): 收藏夹 id

        Returns:
            list[GraphicsContent]: 图文内容列表
        """
        from bilibili_api.favorite_list import get_video_favorite_list_content

        from .favlist import FavData

        # 只会取一页，20 个
        fav_dict = await get_video_favorite_list_content(fav_id)

        if fav_dict["medias"] is None:
            raise ParseException("收藏夹内容为空, 或被风控")

        favdata = convert(fav_dict, FavData)

        return self.result(
            title=favdata.title,
            timestamp=favdata.timestamp,
            author=self.create_author(favdata.info.upper.name, favdata.info.upper.face),
            contents=[
                self.create_graphics_content(fav.cover, fav.desc)
                for fav in favdata.medias
            ],
        )

    async def _get_video(
        self, *, bvid: str | None = None, avid: int | None = None
    ) -> Video:
        """解析视频信息

        Args:
            bvid (str | None): bvid
            avid (int | None): avid
        """
        if avid:
            return Video(aid=avid, credential=await self.login.credential)
        elif bvid:
            return Video(bvid=bvid, credential=await self.login.credential)
        else:
            raise ParseException("avid 和 bvid 至少指定一项")

    async def extract_download_urls(
        self,
        video: Video | None = None,
        *,
        bvid: str | None = None,
        avid: int | None = None,
        page_index: int = 0,
    ) -> "DownloadURLs":
        """解析视频下载链接

        Args:
            video (Video | None): 视频对象
            bvid (str | None): bvid
            avid (int | None): avid
            page_index (int): 页索引 = 页码 - 1
        """

        from bilibili_api.video import (
            AudioStreamDownloadURL,
            MP4StreamDownloadURL,
            VideoDownloadURLDataDetecter,
            VideoStreamDownloadURL,
        )

        if video is None:
            video = await self._get_video(bvid=bvid, avid=avid)

        # 获取下载数据
        download_url_data = await video.get_download_url(page_index=page_index)
        # Normalize hvc1 streams so bilibili-api can recognize them as HEV.
        for video_data in download_url_data.get("dash", {}).get("video", []):
            codecs = video_data.get("codecs", "")
            if isinstance(codecs, str) and codecs.startswith("hvc1"):
                video_data["codecs"] = f"hev,{codecs}"
        detecter = VideoDownloadURLDataDetecter(download_url_data)
        streams = detecter.detect_best_streams(
            video_max_quality=self.video_quality,
            codecs=self.video_codecs,
            no_dolby_video=True,
            no_hdr=True,
        )
        dash_data = download_url_data.get("dash") or {}
        if not streams:
            raise DownloadException("未找到可下载的视频流（可能是所选编码无对应流）")
        video_stream = streams[0]
        if isinstance(video_stream, MP4StreamDownloadURL):
            return DownloadURLs(video_stream.url)
        if not isinstance(video_stream, VideoStreamDownloadURL):
            raise DownloadException("未找到可下载的视频流")
        logger.debug(
            f"视频流质量: {video_stream.video_quality.name}, 编码: {video_stream.video_codecs}"
        )
        video_backups = tuple(video_stream.backup_url or ())

        audio_stream = streams[1] if len(streams) > 1 else None
        if not isinstance(audio_stream, AudioStreamDownloadURL):
            return DownloadURLs(video_stream.url, None, video_backups)
        logger.debug(f"音频流质量: {audio_stream.audio_quality.name}")
        return DownloadURLs(
            video_stream.url,
            audio_stream.url,
            video_backups,
            tuple(audio_stream.backup_url or ()),
        )

    async def _exceeds_size_limit(self, v_url: str, a_url: str) -> bool:
        """下载 DASH 分轨前先探测音视频总大小，避免合并后才发现超限。"""
        sizes = await asyncio.gather(
            self._probe_size(v_url),
            self._probe_size(a_url),
        )
        total = sum(sizes)
        if total <= 0:
            return False
        return total > self.cfg.max_size

    async def _probe_size(self, url: str) -> int:
        """探测媒体大小，失败或超时返回 0 表示未知。"""

        async def probe() -> int:
            async with self.session.head(
                url, headers=self.headers, allow_redirects=True
            ) as resp:
                if resp.status == 200 and resp.content_length:
                    return int(resp.content_length)
            return 0

        try:
            return await asyncio.wait_for(probe(), timeout=3)
        except Exception:
            return 0
