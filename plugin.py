# -*- coding: utf-8 -*-
"""MaiBot adapter for Zhalslar/astrbot_plugin_parser core parsers."""
from __future__ import annotations

import asyncio
import base64
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from maibot_sdk import Command, Field, HookHandler, MaiBotPlugin, PluginConfigBase
from maibot_sdk.types import HookMode, HookOrder

PLUGIN_DIR = Path(__file__).resolve().parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from .core.config import PluginConfig as CorePluginConfig
from .core.data import DynamicContent, FileContent, GraphicsContent, ImageContent, ParseResult, TextContent, VideoContent
from .core.download import Downloader
from .core.exception import ParseException
from .core.parsers import BaseParser, BilibiliParser
from .sender import ApiSettings, get_message, image_segment, send_file, send_group_forward, send_image, send_text, send_video, text_segment

URL_RE = re.compile(r"https?://[^\s\]\)）>\"']+")
AT_TEXT_RE = re.compile(r"<@!?([^>\s]+)>")


class PluginSectionConfig(PluginConfigBase):
    __ui_label__ = "插件设置"
    __ui_order__ = 0

    name: str = Field(default="multi_platform_parser", description="插件名称", json_schema_extra={"hidden": True})
    config_version: str = Field(default="1.13.0", description="配置文件版本", json_schema_extra={"hidden": True})
    version: str = Field(default="1.13.0", description="插件版本", json_schema_extra={"hidden": True})
    enabled: bool = Field(default=True, description="是否启用插件", json_schema_extra={"label": "启用插件", "hint": "关闭后插件完全停止工作", "order": 0})
    admin_qqs: list[str] = Field(default_factory=list, description="管理员QQ号列表", json_schema_extra={"label": "管理员QQ号", "hint": "只有管理员可以使用开启/关闭解析和登录B站命令，支持多个QQ号", "order": 1})


class ParserSectionConfig(PluginConfigBase):
    __ui_label__ = "解析设置"
    __ui_order__ = 1

    enable_bilibili: bool = Field(default=True, description="启用B站解析", json_schema_extra={"label": "B站", "hint": "开启B站链接解析", "order": 0})
    enable_douyin: bool = Field(default=True, description="启用抖音解析", json_schema_extra={"label": "抖音", "hint": "开启抖音链接解析", "order": 1})
    enable_xhs: bool = Field(default=True, description="启用小红书解析", json_schema_extra={"label": "小红书", "hint": "开启小红书链接解析", "order": 2})
    enable_xiaoheihe: bool = Field(default=True, description="启用小黑盒解析", json_schema_extra={"label": "小黑盒", "hint": "开启小黑盒链接解析", "order": 3})
    enable_acfun: bool = Field(default=True, description="启用A站解析", json_schema_extra={"label": "A站", "hint": "开启A站链接解析", "order": 4})
    enable_instagram: bool = Field(default=True, description="启用Instagram解析", json_schema_extra={"label": "Instagram", "hint": "开启Instagram链接解析", "order": 5})
    enable_iwara: bool = Field(default=False, description="启用iwara解析（成人内容平台，请谨慎开启）", json_schema_extra={"label": "iwara", "hint": "成人内容平台，默认关闭，请谨慎开启", "order": 6})
    enable_kuaishou: bool = Field(default=True, description="启用快手解析", json_schema_extra={"label": "快手", "hint": "开启快手链接解析", "order": 7})
    enable_ncm: bool = Field(default=True, description="启用网易云音乐解析", json_schema_extra={"label": "网易云音乐", "hint": "开启网易云音乐链接解析", "order": 8})
    enable_nga: bool = Field(default=True, description="启用NGA解析", json_schema_extra={"label": "NGA", "hint": "开启NGA链接解析", "order": 9})
    enable_shipinhao: bool = Field(default=True, description="启用微信视频号解析", json_schema_extra={"label": "微信视频号", "hint": "开启微信视频号链接解析，需在「更多设置」中开启 shipinhao_confirm_thirdparty 才会实际生效", "order": 10})
    enable_tiktok: bool = Field(default=True, description="启用TikTok解析", json_schema_extra={"label": "TikTok", "hint": "开启TikTok链接解析", "order": 11})
    enable_twitter: bool = Field(default=True, description="启用Twitter/X解析", json_schema_extra={"label": "Twitter/X", "hint": "通过 FxTwitter 解析公开推文，需在「更多设置」中开启 twitter_confirm_thirdparty 才会实际生效", "order": 12})
    enable_weibo: bool = Field(default=True, description="启用微博解析", json_schema_extra={"label": "微博", "hint": "开启微博链接解析", "order": 13})
    enable_youtube: bool = Field(default=True, description="启用YouTube解析", json_schema_extra={"label": "YouTube", "hint": "开启YouTube链接解析", "order": 14})
    enable_zhihu: bool = Field(default=True, description="启用知乎解析", json_schema_extra={"label": "知乎", "hint": "开启知乎链接解析", "order": 15})
    enable_pixiv: bool = Field(default=False, description="启用Pixiv解析（需配置Cookie，含R18内容）", json_schema_extra={"label": "Pixiv", "hint": "Pixiv解析需配置Cookie才能访问，含R18内容，默认关闭", "order": 16})
    enable_allcpp: bool = Field(default=True, description="启用CPP无差别同人站解析", json_schema_extra={"label": "CPP无差别", "hint": "开启 allcpp.cn 链接解析，展品试阅图集可能需要配置Cookie", "order": 30})
    enable_metube: bool = Field(default=False, description="启用Metube解析", json_schema_extra={"label": "Metube", "hint": "通过你自建的 Metube 服务解析/下载链接，默认关闭，需在「更多设置」中开启 metube_confirm 才会实际生效", "order": 31})
    enable_qzone: bool = Field(default=False, description="启用QQ空间解析", json_schema_extra={"label": "QQ空间", "hint": "开启QQ空间分享链接解析，默认关闭，需在「更多设置」中开启 qzone_confirm_thirdparty 才会实际生效", "order": 32})

    enable_github: bool = Field(default=True, description="启用GitHub解析", json_schema_extra={"label": "GitHub", "hint": "解析 GitHub 公开仓库主页，发送仓库预览卡片", "order": 40})
    enable_gitee: bool = Field(default=True, description="启用Gitee解析", json_schema_extra={"label": "Gitee", "hint": "解析 Gitee 公开仓库与 Issue", "order": 41})
    enable_gitlab: bool = Field(default=True, description="启用GitLab解析", json_schema_extra={"label": "GitLab", "hint": "解析 GitLab.com 公开仓库与 Issue", "order": 42})
    enable_v2ex: bool = Field(default=True, description="启用V2EX解析", json_schema_extra={"label": "V2EX", "hint": "解析 V2EX 公开主题主帖", "order": 43})
    enable_linuxdo: bool = Field(default=True, description="启用Linux DO解析", json_schema_extra={"label": "Linux DO", "hint": "解析 Linux DO 公开主题主帖，部分主题需要 Cookie", "order": 44})
    enable_cnblogs: bool = Field(default=True, description="启用博客园解析", json_schema_extra={"label": "博客园", "hint": "解析博客园文章正文与配图", "order": 45})
    enable_csdn: bool = Field(default=True, description="启用CSDN解析", json_schema_extra={"label": "CSDN", "hint": "解析 CSDN 文章正文与配图", "order": 46})
    enable_douban: bool = Field(default=True, description="启用豆瓣解析", json_schema_extra={"label": "豆瓣", "hint": "解析豆瓣电影、图书条目与公开小组帖", "order": 47})
    enable_hupu: bool = Field(default=True, description="启用虎扑解析", json_schema_extra={"label": "虎扑", "hint": "解析虎扑主帖分享，视频通过 yt-dlp 下载", "order": 48})
    enable_toutiao: bool = Field(default=True, description="启用今日头条解析", json_schema_extra={"label": "今日头条", "hint": "解析今日头条公开内容", "order": 49})
    enable_steam: bool = Field(default=True, description="启用Steam解析", json_schema_extra={"label": "Steam", "hint": "解析 Steam 商店页信息与演示视频", "order": 50})
    enable_taptap: bool = Field(default=True, description="启用TapTap解析", json_schema_extra={"label": "TapTap", "hint": "解析 TapTap 公开动态与探索帖", "order": 51})
    enable_miyoushe: bool = Field(default=True, description="启用米游社解析", json_schema_extra={"label": "米游社", "hint": "解析米游社公开帖子图文与视频", "order": 52})
    enable_weishi: bool = Field(default=True, description="启用微视解析", json_schema_extra={"label": "微视", "hint": "解析微视公开视频分享链接", "order": 53})
    enable_qqchannel: bool = Field(default=True, description="启用腾讯频道解析", json_schema_extra={"label": "腾讯频道", "hint": "解析腾讯频道公开帖子分享", "order": 54})
    enable_fanqie: bool = Field(default=True, description="启用番茄小说解析", json_schema_extra={"label": "番茄小说", "hint": "解析番茄小说作品页信息", "order": 55})
    enable_wechat_article: bool = Field(default=True, description="启用微信公众号文章解析", json_schema_extra={"label": "公众号文章", "hint": "解析微信公众号文章正文与配图", "order": 56})
    enable_tieba: bool = Field(default=True, description="启用贴吧解析", json_schema_extra={"label": "贴吧", "hint": "解析百度贴吧帖子首帖图文与视频，部分帖子需要配置 Cookie", "order": 57})

    group_whitelist: list[str] = Field(default_factory=list, description="只在这些QQ群自动解析", json_schema_extra={"label": "群白名单", "hint": "空列表表示所有群都允许解析", "order": 17})
    block_ai_reply: bool = Field(default=True, description="命中链接后阻止麦麦继续触发普通聊天", json_schema_extra={"label": "阻止AI回复", "hint": "开启后命中链接时麦麦不会继续聊天", "order": 18})
    debounce_seconds: int = Field(default=120, description="同一会话同一链接去重时间（秒）", ge=0, json_schema_extra={"label": "去重时间(秒)", "hint": "同一会话同一链接在此时间内不会重复解析", "order": 19})
    max_images: int = Field(default=9, description="单条链接最多发送图片数", ge=1, le=30, json_schema_extra={"label": "最大图片数", "hint": "单条链接最多发送多少张图片", "order": 20})
    max_text_chars: int = Field(default=700, description="摘要正文最大字符数", ge=80, le=3000, json_schema_extra={"label": "最大文字长度", "hint": "摘要正文的最大字符数", "order": 21})
    send_images: bool = Field(default=True, description="是否发送图片", json_schema_extra={"label": "发送图片", "hint": "是否发送解析到的图片", "order": 23})
    send_video: bool = Field(default=True, description="是否发送视频", json_schema_extra={"label": "发送视频", "hint": "是否发送解析到的视频", "order": 24})
    use_forward_for_multi: bool = Field(default=True, description="群聊多图/图文是否使用合并转发", json_schema_extra={"label": "合并转发", "hint": "群聊中多图或图文混排时使用合并转发", "order": 25})
    pixiv_use_forward: bool = Field(default=True, description="Pixiv图片使用合并转发逐张发送（关闭则合成为PDF）", json_schema_extra={"label": "Pixiv合并转发", "hint": "开启后Pixiv图片通过合并转发逐张发送，关闭则合成为PDF文件", "order": 26})
    source_max_size_mb: int = Field(default=80, description="单个媒体最大下载大小（MB），范围1-300", ge=1, le=300, json_schema_extra={"label": "最大文件大小(MB)", "hint": "单个媒体文件的最大下载大小，范围：1-300MB", "order": 27})
    source_max_minutes: int = Field(default=8, description="视频最大时长（分钟），范围1-60", ge=1, le=60, json_schema_extra={"label": "最大视频时长(分钟)", "hint": "视频的最大时长限制，范围：1-60分钟", "order": 28})
    require_at_in_group: bool = Field(default=True, description="群聊中必须@机器人才触发解析", json_schema_extra={"label": "群聊需@机器人", "hint": "开启后，群聊消息只有@机器人时才会触发解析；私聊不受影响", "order": 33})
    enable_reply_parse: bool = Field(default=False, description="开启引用消息中的链接解析", json_schema_extra={"label": "引用消息解析", "hint": "开启后，引用（回复）一条含链接的消息并@机器人时，也会解析其中的链接", "order": 34})
    metube_url: str = Field(default="http://127.0.0.1:8081", description="Metube 服务地址", json_schema_extra={"label": "Metube地址", "hint": "你自建的 Metube 服务地址，如 http://127.0.0.1:8081；若部署在子路径需带上路径", "order": 35})
    video_skip_header: bool = Field(default=False, description="视频链接不重复发送UP主/标题/简介", json_schema_extra={"label": "视频不重复简介", "hint": "开启后，只有视频的解析结果不再先发送UP主、标题和视频介绍，直接发送视频本身", "order": 36})


class MoreSectionConfig(PluginConfigBase):
    __ui_label__ = "更多设置"
    __ui_order__ = 2

    pixiv_encrypt_image_group: bool = Field(default=True, description="群聊Pixiv图片是否混淆后发送（仅R18/R18G作品）", json_schema_extra={"label": "群聊Pixiv图片混淆", "hint": "开启后，群聊中仅对R18/R18G作品的图片进行像素混淆加密处理，默认开启", "order": 0})
    pixiv_encrypt_image_private: bool = Field(default=False, description="私聊Pixiv图片是否混淆后发送（仅R18/R18G作品）", json_schema_extra={"label": "私聊Pixiv图片混淆", "hint": "开启后，私聊中仅对R18/R18G作品的图片进行像素混淆加密处理，默认关闭", "order": 1})
    twitter_confirm_thirdparty: bool = Field(default=False, description="Twitter/X第三方服务确认", json_schema_extra={"label": "Twitter第三方确认", "hint": "Twitter/X解析需将推文链接发送到第三方服务 api.fxtwitter.com，开启此项表示已知悉此风险并同意使用。关闭时即使enable_twitter=true也不会解析Twitter/X链接", "order": 2})
    shipinhao_confirm_thirdparty: bool = Field(default=False, description="微信视频号第三方服务确认", json_schema_extra={"label": "视频号第三方确认", "hint": "微信视频号解析需将分享链接发送到第三方服务腾讯元宝(yuanbao.tencent.com)，开启此项表示已知悉此风险并同意使用。关闭时即使enable_shipinhao=true也不会解析视频号链接", "order": 3})
    qzone_confirm_thirdparty: bool = Field(default=False, description="QQ空间SnowLuma服务确认", json_schema_extra={"label": "QQ空间SnowLuma确认", "hint": "QQ空间解析需通过 SnowLuma 服务获取登录态凭证（OneBot get_credentials），开启此项表示已知悉并同意。关闭时即使enable_qzone=true也不会解析QQ空间链接", "order": 4})
    metube_confirm: bool = Field(default=False, description="Metube 服务确认", json_schema_extra={"label": "Metube确认", "hint": "Metube 解析会把待解析链接提交到你自建的 Metube 服务处理，开启此项表示已知悉。关闭时即使enable_metube=true也不会解析", "order": 5})
    tiktok_confirm_thirdparty: bool = Field(default=False, description="TikTok图文第三方服务确认", json_schema_extra={"label": "TikTok图文第三方确认", "hint": "TikTok 图文作品需将链接提交到第三方服务 tikwm.com 解析，开启此项表示已知悉此风险并同意使用。关闭时 TikTok 图文作品会解析失败，普通视频不受影响", "order": 6})


class NetworkSectionConfig(PluginConfigBase):
    __ui_label__ = "网络设置"
    __ui_order__ = 3

    proxy: str = Field(default="", description="解析/下载代理", json_schema_extra={"label": "代理地址", "hint": "例如 http://127.0.0.1:7890，留空则不使用代理", "order": 0})
    proxy_bilibili: bool = Field(default=False, description="B站使用代理", json_schema_extra={"label": "B站代理", "hint": "B站请求是否走代理", "order": 1})
    proxy_douyin: bool = Field(default=False, description="抖音使用代理", json_schema_extra={"label": "抖音代理", "hint": "抖音请求是否走代理", "order": 2})
    proxy_xhs: bool = Field(default=False, description="小红书使用代理", json_schema_extra={"label": "小红书代理", "hint": "小红书请求是否走代理", "order": 3})
    proxy_xiaoheihe: bool = Field(default=False, description="小黑盒使用代理", json_schema_extra={"label": "小黑盒代理", "hint": "小黑盒请求是否走代理", "order": 4})
    proxy_acfun: bool = Field(default=False, description="A站使用代理", json_schema_extra={"label": "A站代理", "hint": "A站请求是否走代理", "order": 5})
    proxy_instagram: bool = Field(default=True, description="Instagram使用代理", json_schema_extra={"label": "Instagram代理", "hint": "Instagram请求是否走代理，默认开启。留空代理地址则直连，但直连国内网络通常不可用", "order": 6})
    proxy_iwara: bool = Field(default=True, description="iwara使用代理", json_schema_extra={"label": "iwara代理", "hint": "iwara请求是否走代理，默认开启。留空代理地址则直连，但直连国内网络通常不可用", "order": 7})
    proxy_kuaishou: bool = Field(default=False, description="快手使用代理", json_schema_extra={"label": "快手代理", "hint": "快手请求是否走代理", "order": 8})
    proxy_ncm: bool = Field(default=False, description="网易云音乐使用代理", json_schema_extra={"label": "网易云音乐代理", "hint": "网易云音乐请求是否走代理", "order": 9})
    proxy_nga: bool = Field(default=False, description="NGA使用代理", json_schema_extra={"label": "NGA代理", "hint": "NGA请求是否走代理", "order": 10})
    proxy_shipinhao: bool = Field(default=False, description="微信视频号使用代理", json_schema_extra={"label": "微信视频号代理", "hint": "微信视频号请求是否走代理", "order": 11})
    proxy_tiktok: bool = Field(default=True, description="TikTok使用代理", json_schema_extra={"label": "TikTok代理", "hint": "TikTok请求是否走代理，默认开启。留空代理地址则直连，但直连国内网络通常不可用", "order": 12})
    proxy_twitter: bool = Field(default=True, description="Twitter/X使用代理", json_schema_extra={"label": "Twitter/X代理", "hint": "Twitter/X请求是否走代理，默认开启。留空代理地址则直连，但直连国内网络通常不可用", "order": 13})
    proxy_weibo: bool = Field(default=False, description="微博使用代理", json_schema_extra={"label": "微博代理", "hint": "微博请求是否走代理", "order": 14})
    proxy_youtube: bool = Field(default=True, description="YouTube使用代理", json_schema_extra={"label": "YouTube代理", "hint": "YouTube请求是否走代理，默认开启。留空代理地址则直连，但直连国内网络通常不可用", "order": 15})
    proxy_zhihu: bool = Field(default=False, description="知乎使用代理", json_schema_extra={"label": "知乎代理", "hint": "知乎请求是否走代理", "order": 16})
    proxy_pixiv: bool = Field(default=True, description="Pixiv使用代理", json_schema_extra={"label": "Pixiv代理", "hint": "Pixiv请求是否走代理，默认开启。留空代理地址则直连，但直连国内网络通常不可用", "order": 17})
    proxy_allcpp: bool = Field(default=False, description="CPP无差别使用代理", json_schema_extra={"label": "CPP无差别代理", "hint": "CPP无差别请求是否走代理", "order": 21})
    proxy_metube: bool = Field(default=False, description="Metube使用代理", json_schema_extra={"label": "Metube代理", "hint": "请求 Metube 服务是否走代理（本地服务通常无需开启）", "order": 22})
    proxy_qzone: bool = Field(default=False, description="QQ空间使用代理", json_schema_extra={"label": "QQ空间代理", "hint": "QQ空间请求是否走代理", "order": 23})
    proxy_github: bool = Field(default=False, description="GitHub使用代理", json_schema_extra={"label": "GitHub代理", "hint": "GitHub 请求是否走代理", "order": 24})
    proxy_gitee: bool = Field(default=False, description="Gitee使用代理", json_schema_extra={"label": "Gitee代理", "hint": "Gitee 请求是否走代理", "order": 25})
    proxy_gitlab: bool = Field(default=False, description="GitLab使用代理", json_schema_extra={"label": "GitLab代理", "hint": "GitLab 请求是否走代理", "order": 26})
    proxy_v2ex: bool = Field(default=False, description="V2EX使用代理", json_schema_extra={"label": "V2EX代理", "hint": "V2EX 请求是否走代理", "order": 27})
    proxy_linuxdo: bool = Field(default=False, description="Linux DO使用代理", json_schema_extra={"label": "Linux DO代理", "hint": "Linux DO 请求是否走代理", "order": 28})
    proxy_cnblogs: bool = Field(default=False, description="博客园使用代理", json_schema_extra={"label": "博客园代理", "hint": "博客园请求是否走代理", "order": 29})
    proxy_csdn: bool = Field(default=False, description="CSDN使用代理", json_schema_extra={"label": "CSDN代理", "hint": "CSDN 请求是否走代理", "order": 30})
    proxy_douban: bool = Field(default=False, description="豆瓣使用代理", json_schema_extra={"label": "豆瓣代理", "hint": "豆瓣请求是否走代理", "order": 31})
    proxy_hupu: bool = Field(default=False, description="虎扑使用代理", json_schema_extra={"label": "虎扑代理", "hint": "虎扑请求是否走代理", "order": 32})
    proxy_toutiao: bool = Field(default=False, description="今日头条使用代理", json_schema_extra={"label": "今日头条代理", "hint": "今日头条请求是否走代理", "order": 33})
    proxy_steam: bool = Field(default=False, description="Steam使用代理", json_schema_extra={"label": "Steam代理", "hint": "Steam 请求是否走代理", "order": 34})
    proxy_taptap: bool = Field(default=False, description="TapTap使用代理", json_schema_extra={"label": "TapTap代理", "hint": "TapTap 请求是否走代理", "order": 35})
    proxy_miyoushe: bool = Field(default=False, description="米游社使用代理", json_schema_extra={"label": "米游社代理", "hint": "米游社请求是否走代理", "order": 36})
    proxy_weishi: bool = Field(default=False, description="微视使用代理", json_schema_extra={"label": "微视代理", "hint": "微视请求是否走代理", "order": 37})
    proxy_qqchannel: bool = Field(default=False, description="腾讯频道使用代理", json_schema_extra={"label": "腾讯频道代理", "hint": "腾讯频道请求是否走代理", "order": 38})
    proxy_fanqie: bool = Field(default=False, description="番茄小说使用代理", json_schema_extra={"label": "番茄小说代理", "hint": "番茄小说请求是否走代理", "order": 39})
    proxy_wechat_article: bool = Field(default=False, description="公众号文章使用代理", json_schema_extra={"label": "公众号文章代理", "hint": "微信公众号文章请求是否走代理", "order": 40})
    proxy_tieba: bool = Field(default=False, description="贴吧使用代理", json_schema_extra={"label": "贴吧代理", "hint": "贴吧请求是否走代理", "order": 41})
    common_timeout: int = Field(default=30, description="普通请求超时秒数", ge=5, le=120, json_schema_extra={"label": "请求超时(秒)", "hint": "普通请求的超时时间", "order": 18})
    download_timeout: int = Field(default=120, description="下载超时秒数", ge=10, le=600, json_schema_extra={"label": "下载超时(秒)", "hint": "文件下载的超时时间", "order": 19})
    download_retry_times: int = Field(default=1, description="下载重试次数", ge=0, le=5, json_schema_extra={"label": "下载重试次数", "hint": "下载失败时的重试次数", "order": 20})


class CookieSectionConfig(PluginConfigBase):
    __ui_label__ = "Cookie设置"
    __ui_order__ = 4

    bilibili: str = Field(default="", description="B站 Cookie", json_schema_extra={"label": "B站", "hint": "B站账号的Cookie，可选", "order": 0})
    douyin: str = Field(default="", description="抖音 Cookie", json_schema_extra={"label": "抖音", "hint": "抖音账号的Cookie，可选", "order": 1})
    xhs: str = Field(default="", description="小红书 Cookie", json_schema_extra={"label": "小红书", "hint": "小红书账号的Cookie，可选", "order": 2})
    xiaoheihe: str = Field(default="", description="小黑盒 Cookie", json_schema_extra={"label": "小黑盒", "hint": "小黑盒账号的Cookie，可选", "order": 3})
    acfun: str = Field(default="", description="A站 Cookie", json_schema_extra={"label": "A站", "hint": "A站账号的Cookie，可选", "order": 4})
    instagram: str = Field(default="", description="Instagram Cookie", json_schema_extra={"label": "Instagram", "hint": "Instagram账号的Cookie，可选", "order": 5})
    iwara: str = Field(default="", description="iwara Cookie", json_schema_extra={"label": "iwara", "hint": "iwara账号的Cookie，可选", "order": 6})
    kuaishou: str = Field(default="", description="快手 Cookie", json_schema_extra={"label": "快手", "hint": "快手账号的Cookie，可选", "order": 7})
    ncm: str = Field(default="", description="网易云音乐 Cookie", json_schema_extra={"label": "网易云音乐", "hint": "网易云音乐账号的Cookie，可选", "order": 8})
    nga: str = Field(default="", description="NGA Cookie", json_schema_extra={"label": "NGA", "hint": "NGA账号的Cookie，可选", "order": 9})
    shipinhao: str = Field(default="", description="微信视频号 Cookie", json_schema_extra={"label": "微信视频号", "hint": "微信视频号的Cookie，可选", "order": 10})
    tiktok: str = Field(default="", description="TikTok Cookie", json_schema_extra={"label": "TikTok", "hint": "TikTok账号的Cookie，可选", "order": 11})
    twitter: str = Field(default="", description="Twitter/X Cookie", json_schema_extra={"label": "Twitter/X", "hint": "Twitter/X账号的Cookie，可选", "order": 12})
    weibo: str = Field(default="", description="微博 Cookie", json_schema_extra={"label": "微博", "hint": "微博账号的Cookie，可选", "order": 13})
    youtube: str = Field(default="", description="YouTube Cookie", json_schema_extra={"label": "YouTube", "hint": "YouTube账号的Cookie，可选", "order": 14})
    zhihu: str = Field(default="", description="知乎 Cookie", json_schema_extra={"label": "知乎", "hint": "知乎账号的Cookie，可选", "order": 15})
    pixiv: str = Field(default="", description="Pixiv Cookie", json_schema_extra={"label": "Pixiv", "hint": "Pixiv账号的Cookie，必填，否则无法解析", "order": 16})
    allcpp: str = Field(default="", description="CPP无差别 Cookie", json_schema_extra={"label": "CPP无差别", "hint": "CPP无差别账号的Cookie，可选，配置后可解析试阅图集", "order": 17})
    qzone: str = Field(default="", description="QQ空间 Cookie", json_schema_extra={"label": "QQ空间", "hint": "QQ空间手动Cookie，SnowLuma不可用时作为回退，可选", "order": 18})
    linuxdo: str = Field(default="", description="Linux DO Cookie", json_schema_extra={"label": "Linux DO", "hint": "Linux DO 账号Cookie，可选，部分主题需要登录后访问", "order": 19})
    tieba: str = Field(default="", description="贴吧 Cookie", json_schema_extra={"label": "贴吧", "hint": "百度贴吧账号Cookie，可选，部分帖子需要登录后访问", "order": 20})


class ApiConfig(PluginConfigBase):
    __ui_label__ = "API设置"
    __ui_order__ = 5

    host: str = Field(default="127.0.0.1", description="OneBot HTTP API 主机", json_schema_extra={"label": "主机地址", "hint": "OneBot HTTP API 的主机地址", "order": 0})
    port: int = Field(default=3000, description="OneBot HTTP API 端口", ge=1, le=65535, json_schema_extra={"label": "端口", "hint": "OneBot HTTP API 的端口号", "order": 1})
    token: str = Field(default="", description="OneBot HTTP API Token", json_schema_extra={"label": "Token", "hint": "OneBot HTTP API 的认证Token，可选", "order": 2})
    bot_uin: str = Field(default="", description="发送合并转发节点时使用的 bot QQ", json_schema_extra={"label": "Bot QQ", "hint": "发送合并转发时使用的机器人QQ号，可选", "order": 3})


class PluginConfig(PluginConfigBase):
    __ui_label__ = "全部配置"

    plugin: PluginSectionConfig = Field(default_factory=PluginSectionConfig)
    parser: ParserSectionConfig = Field(default_factory=ParserSectionConfig)
    more: MoreSectionConfig = Field(default_factory=MoreSectionConfig)
    network: NetworkSectionConfig = Field(default_factory=NetworkSectionConfig)
    cookies: CookieSectionConfig = Field(default_factory=CookieSectionConfig)
    api: ApiConfig = Field(default_factory=ApiConfig)


class MultiPlatformParserPlugin(MaiBotPlugin):
    """自动解析抖音、小红书、小黑盒等社媒链接。"""

    config_model = PluginConfig
    config_reload_subscriptions: tuple[str, ...] = ()

    _downloader: Downloader | None = None
    _parsers: list[BaseParser] = []
    _recent: dict[tuple[str, str], float] = {}
    _inflight: set[tuple[str, str]] = set()
    _blacklist: set[str] = set()

    async def on_load(self) -> None:
        if not self.config.plugin.enabled:
            self.ctx.logger.info("Multi platform parser disabled")
            return
        core_cfg = self._build_core_config()
        self._downloader = Downloader(core_cfg)

        enabled = set(core_cfg.parser.enabled_platforms())
        self._parsers = [
            parser_cls(core_cfg, self._downloader)
            for parser_cls in BaseParser.get_all_subclass()
            if parser_cls.platform.name in enabled
        ]
        self._load_v2_parsers()
        names = ", ".join(parser.platform.display_name for parser in self._parsers) or "none"
        self.ctx.logger.info("Multi platform parser loaded: %s", names)

    def _load_v2_parsers(self) -> None:
        """加载上游 v2 架构移植过来的新平台解析器；缺失依赖时只跳过这批解析器。"""
        try:
            from .core.v2.config import PluginConfig as V2PluginConfig
            from .core.v2.parsers import BaseParser as V2BaseParser
        except Exception as exc:  # noqa: BLE001 - 缺少可选依赖时不应影响插件整体加载
            self.ctx.logger.warning("上游 v2 解析器依赖缺失，新平台解析不可用: %s", exc)
            return

        v2_cfg = V2PluginConfig(
            data_dir=self._data_dir(),
            cache_dir=self._runtime_dir(),
            enabled_platforms=self._v2_enabled_platforms(),
            use_proxy_platforms=self._v2_proxy_platforms(),
            cookies=self._v2_cookies(),
            proxy=(self.config.network.proxy or "").strip() or None,
            common_timeout=self.config.network.common_timeout,
            download_timeout=self.config.network.download_timeout,
            download_retry_times=self.config.network.download_retry_times,
            source_max_size=self.config.parser.source_max_size_mb,
            source_max_minute=self.config.parser.source_max_minutes,
            debounce_interval=self.config.parser.debounce_seconds,
            # 移植版不渲染预览卡片，标题/正文已由 _format_header 发送
            render_card=True,
        )
        enabled = set(v2_cfg.parser.enabled_platforms())
        loaded: list[Any] = []
        for parser_cls in V2BaseParser.get_all_subclass():
            if parser_cls.platform.name not in enabled:
                continue
            try:
                loaded.append(parser_cls(v2_cfg))
            except Exception as exc:  # noqa: BLE001 - 单个解析器初始化失败不影响其他平台
                self.ctx.logger.warning("v2 解析器 %s 初始化失败: %s", parser_cls.platform.name, exc)
        self._parsers.extend(loaded)

    def _v2_enabled_platforms(self) -> list[str]:
        parser = self.config.parser
        mapping = {
            "github": parser.enable_github,
            "gitee": parser.enable_gitee,
            "gitlab": parser.enable_gitlab,
            "v2ex": parser.enable_v2ex,
            "linuxdo": parser.enable_linuxdo,
            "cnblogs": parser.enable_cnblogs,
            "csdn": parser.enable_csdn,
            "douban": parser.enable_douban,
            "hupu": parser.enable_hupu,
            "toutiao": parser.enable_toutiao,
            "steam": parser.enable_steam,
            "taptap": parser.enable_taptap,
            "miyoushe": parser.enable_miyoushe,
            "weishi": parser.enable_weishi,
            "qqchannel": parser.enable_qqchannel,
            "fanqie": parser.enable_fanqie,
            "wechat_article": parser.enable_wechat_article,
            "tieba": parser.enable_tieba,
            "xiaohongshu": parser.enable_xhs,
            "xiaoheihe": parser.enable_xiaoheihe,
        }
        if parser.enable_twitter:
            if self.config.more.twitter_confirm_thirdparty:
                mapping["x"] = True
            else:
                self.ctx.logger.warning("Twitter/X 解析已启用但未开启第三方服务确认（twitter_confirm_thirdparty=false），跳过 Twitter/X 解析。Twitter/X 解析需将推文链接发送到第三方服务 api.fxtwitter.com，请在「更多设置」中开启 twitter_confirm_thirdparty 以表示知悉")
        return [name for name, opened in mapping.items() if opened]

    def _v2_proxy_platforms(self) -> list[str]:
        network = self.config.network
        mapping = {
            "github": network.proxy_github,
            "gitee": network.proxy_gitee,
            "gitlab": network.proxy_gitlab,
            "v2ex": network.proxy_v2ex,
            "linuxdo": network.proxy_linuxdo,
            "cnblogs": network.proxy_cnblogs,
            "csdn": network.proxy_csdn,
            "douban": network.proxy_douban,
            "hupu": network.proxy_hupu,
            "toutiao": network.proxy_toutiao,
            "steam": network.proxy_steam,
            "taptap": network.proxy_taptap,
            "miyoushe": network.proxy_miyoushe,
            "weishi": network.proxy_weishi,
            "qqchannel": network.proxy_qqchannel,
            "fanqie": network.proxy_fanqie,
            "wechat_article": network.proxy_wechat_article,
            "tieba": network.proxy_tieba,
            "xiaohongshu": network.proxy_xhs,
            "xiaoheihe": network.proxy_xiaoheihe,
            "x": network.proxy_twitter,
        }
        return [name for name, opened in mapping.items() if opened]

    def _v2_cookies(self) -> dict[str, str]:
        cookies = self.config.cookies
        return {
            "linuxdo": cookies.linuxdo,
            "tieba": cookies.tieba,
            "xiaohongshu": cookies.xhs,
            "xiaoheihe": cookies.xiaoheihe,
        }

    def _data_dir(self) -> Path:
        """插件持久化目录，由 Host 注入到 ctx.paths.data_dir。"""
        data_dir = Path(self.ctx.paths.data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        self._migrate_legacy_cookies(data_dir)
        return data_dir

    def _runtime_dir(self) -> Path:
        """插件运行时缓存目录，由 Host 注入到 ctx.paths.runtime_dir。"""
        cache_dir = Path(self.ctx.paths.runtime_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir

    def _migrate_legacy_cookies(self, data_dir: Path) -> None:
        """把旧版写在宿主 data/ 根目录下的 Cookie 复制到插件数据目录，仅执行一次。"""
        legacy = (
            Path(__file__).resolve().parents[2]
            / "data"
            / "multi_platform_parser"
            / "cookies"
        )
        target = data_dir / "cookies"
        if target.exists() or not legacy.is_dir():
            return
        try:
            shutil.copytree(legacy, target)
            self.ctx.logger.info("已将旧版 Cookie 迁移到插件数据目录: %s", target)
        except OSError as exc:
            self.ctx.logger.warning("旧版 Cookie 迁移失败: %s", exc)

    async def on_unload(self) -> None:
        for parser in self._parsers:
            await parser.close_session()
        self._parsers = []
        if self._downloader is not None:
            await self._downloader.close()
            self._downloader = None
        self.ctx.logger.info("Multi platform parser unloaded")

    async def on_config_update(self, scope: str, config_data: dict[str, object], version: str) -> None:
        del scope, config_data
        self.ctx.logger.info("Multi platform parser config updated to %s", version)

    @HookHandler(
        hook="chat.receive.after_process",
        name="multi_platform_parser_hook",
        description="自动解析抖音/小红书/小黑盒等平台链接",
        mode=HookMode.BLOCKING,
        order=HookOrder.EARLY,
    )
    async def handle_link(self, **kwargs) -> dict[str, Any] | None:
        if not self.config.plugin.enabled or not self._parsers:
            return None

        message: dict[str, Any] = kwargs.get("message", {}) or {}
        if not self._is_allowed_group(message):
            return None

        session_id = str(message.get("session_id", "") or self._group_or_user_id(message) or "unknown")
        if session_id in self._blacklist:
            return None

        # 群聊中要求 @机器人：未 @ 自己时直接跳过
        if (
            self._get_group_id(message) is not None
            and self.config.parser.require_at_in_group
            and not self._is_at_me(message)
        ):
            return None

        source = self._message_source(message)
        # 引用（回复）消息：拉取被引用消息原文，并入待解析文本
        if self.config.parser.enable_reply_parse:
            reply_source = await self._reply_source(message)
            if reply_source:
                source = f"{source}\n{reply_source}"
        candidates = self._extract_urls(source)
        matched: tuple[Any, str, Any, str] | None = None
        for url in candidates:
            for parser in self._parsers:
                try:
                    keyword, searched = parser.search_url(url)
                    matched = (parser, keyword, searched, url)
                    break
                except Exception:
                    # 移植版与上游 v2 各有一套 ParseException，匹配失败统一跳过
                    continue
            if matched:
                break

        if not matched:
            return None

        parser, keyword, searched, url = matched
        session_id = str(message.get("session_id", "") or self._group_or_user_id(message) or "unknown")
        if not self._claim_link(session_id, url):
            return {"action": "abort"} if self.config.parser.block_ai_reply else None

        self.ctx.logger.info("Multi platform link detected: %s %s", parser.platform.display_name, url)
        stream_id = str(kwargs.get("stream_id", "") or "")
        asyncio.create_task(
            self._process_task(parser, keyword, searched, url, message, stream_id, session_id)
        )

        if self.config.parser.block_ai_reply:
            return {"action": "abort"}
        return None

    async def _process_task(
        self,
        parser: BaseParser,
        keyword: str,
        searched: Any,
        url: str,
        message: dict[str, Any],
        stream_id: str,
        session_id: str,
    ) -> None:
        success = False
        try:
            # 根据群聊/私聊设置Pixiv图片混淆开关
            if parser.platform.name == "pixiv":
                is_group = self._get_group_id(message) is not None
                parser.mycfg.encrypt_image = (
                    self.config.more.pixiv_encrypt_image_group if is_group
                    else self.config.more.pixiv_encrypt_image_private
                )
            result = await parser.parse(keyword, searched)
            from .core.v2.convert import convert_result
            from .core.v2.models import ParseResult as V2ParseResult

            if isinstance(result, V2ParseResult):
                result = convert_result(result)
            if not result.url:
                result.url = url
            await self._send_result(message, result, stream_id)
            success = True
        except Exception as exc:
            self.ctx.logger.warning("Multi platform parser failed for %s: %s", url, exc)
            await self._send_text(f"这个链接解析失败了：{exc}", stream_id, message)
        finally:
            # 只有成功才进入冷却，失败后可以立即重新尝试
            self._release_link(session_id, url, success=success)

    async def _send_result(self, message: dict[str, Any], result: ParseResult, stream_id: str) -> None:
        media_items = self._flatten_contents(result)
        skip_header = self.config.parser.video_skip_header and self._is_video_only(media_items)
        header = "" if skip_header else self._format_header(result)
        text_nodes: list[list[dict[str, Any]]] = []

        if header:
            text_nodes.append([text_segment(header)])

        image_nodes: list[list[dict[str, Any]]] = []
        videos: list[VideoContent | DynamicContent] = []

        image_count = 0
        files: list[FileContent] = []
        for content in media_items:
            if isinstance(content, TextContent):
                if content.text and not skip_header:
                    text_nodes.append([text_segment(self._truncate(content.text, self.config.parser.max_text_chars))])
            elif isinstance(content, GraphicsContent):
                if content.text:
                    image_nodes.append([text_segment(self._truncate(content.text, self.config.parser.max_text_chars))])
                if self.config.parser.send_images and image_count < self.config.parser.max_images:
                    path = await content.get_path()
                    image_nodes.append([image_segment(path)])
                    image_count += 1
            elif isinstance(content, ImageContent):
                if self.config.parser.send_images and image_count < self.config.parser.max_images:
                    path = await content.get_path()
                    image_nodes.append([image_segment(path)])
                    image_count += 1
            elif isinstance(content, FileContent):
                files.append(content)
            elif isinstance(content, (VideoContent, DynamicContent)):
                videos.append(content)

        nodes = text_nodes + image_nodes
        sent_forward = False
        # 合并转发条件：通用合并转发开关开启，或Pixiv合并转发开关开启
        use_forward = self.config.parser.use_forward_for_multi
        if result.platform.name == "pixiv" and self.config.parser.pixiv_use_forward:
            use_forward = True
        if use_forward and len(nodes) > 1:
            self.ctx.logger.info("尝试合并转发: %d 个节点", len(nodes))
            sent_forward = await self._send_forward_via_sdk(nodes, stream_id, message)
            if not sent_forward:
                self.ctx.logger.warning("合并转发失败，回退为逐条发送")

        if not sent_forward:
            if header:
                await self._send_text(header, stream_id, message)
            for node in image_nodes:
                segment = node[0]
                if segment.get("type") == "text":
                    await self._send_text(segment["data"]["text"], stream_id, message)
                elif segment.get("type") == "image":
                    path = self._path_from_file_segment(segment)
                    await self._send_image(path, stream_id, message)

        if self.config.parser.send_video:
            for video in videos[:1]:
                path = await video.get_path()
                await send_video(message, path, self.config.api)

        for file_content in files:
            path = await file_content.get_path()
            await send_file(message, path, file_content.name, self.config.api)

        # 如果是 Pixiv 解析且图片已混淆，发送解密提示
        if result.platform.name == "pixiv" and result.extra.get("encrypted"):
            decrypt_url = "https://nj-1307802825.cos-website.ap-nanjing.myqcloud.com/hunxiao//"
            decrypt_msg = f"图片已混淆加密，访问 {decrypt_url} 上传图片即可解除混淆查看原图"
            await self._send_text(decrypt_msg, stream_id, message)

    async def _send_text(self, text: str, stream_id: str, message: dict[str, Any]) -> None:
        """通过 SDK 发送文本消息。SDK 失败或 stream_id 为空时回退到 OneBot HTTP。"""
        if stream_id:
            try:
                result = await self.ctx.send.text(text, stream_id)
                sent = result if isinstance(result, bool) else bool(result.get("sent", False)) if isinstance(result, dict) else bool(result)
                if sent:
                    return
                self.ctx.logger.warning("SDK send.text 返回 False，回退到 OneBot HTTP")
            except Exception as exc:
                self.ctx.logger.warning("SDK send.text 异常，回退到 OneBot HTTP: %s", exc)
        await send_text(message, text, self.config.api)

    async def _send_image(self, path: Path, stream_id: str, message: dict[str, Any]) -> None:
        """通过 SDK 发送图片（base64）。SDK 失败或 stream_id 为空时回退到 OneBot HTTP。"""
        if stream_id:
            try:
                image_b64 = await asyncio.to_thread(self._read_file_as_base64, path)
                result = await self.ctx.send.image(image_b64, stream_id)
                sent = result if isinstance(result, bool) else bool(result.get("sent", False)) if isinstance(result, dict) else bool(result)
                if sent:
                    return
                self.ctx.logger.warning("SDK send.image 返回 False，回退到 OneBot HTTP")
            except Exception as exc:
                self.ctx.logger.warning("SDK send.image 异常，回退到 OneBot HTTP: %s", exc)
        await send_image(message, path, self.config.api)

    async def _send_text_safe(self, text: str, stream_id: str) -> None:
        """命令处理器专用：通过 SDK 发送文本，失败时仅记录日志（无 HTTP fallback）。"""
        if not stream_id:
            return
        try:
            await self.ctx.send.text(text, stream_id)
        except Exception as exc:
            self.ctx.logger.warning("命令回复发送失败: %s", exc)

    async def _send_image_safe(self, image_b64: str, stream_id: str) -> None:
        """命令处理器专用：通过 SDK 发送图片，失败时仅记录日志（无 HTTP fallback）。"""
        if not stream_id:
            return
        try:
            await self.ctx.send.image(image_b64, stream_id)
        except Exception as exc:
            self.ctx.logger.warning("命令图片发送失败: %s", exc)

    async def _send_forward_via_sdk(self, nodes: list[list[dict[str, Any]]], stream_id: str, message: dict[str, Any]) -> bool:
        """通过 SDK 发送合并转发消息，图片转为 base64。SDK 失败时回退到 OneBot HTTP。"""
        # 先尝试 SDK
        if stream_id:
            forward_messages: list[dict[str, Any]] = []
            for node in nodes:
                content: list[dict[str, Any]] = []
                for seg in node:
                    if seg.get("type") == "image":
                        path = self._path_from_file_segment(seg)
                        image_b64 = await asyncio.to_thread(self._read_file_as_base64, path)
                        content.append({"type": "image", "data": {"file": f"base64://{image_b64}"}})
                    elif seg.get("type") == "text":
                        content.append(seg)
                forward_messages.append({
                    "type": "node",
                    "data": {
                        "name": "麦麦解析",
                        "uin": self.config.api.bot_uin or "10000",
                        "content": content,
                    },
                })

            try:
                result = await self.ctx.send.forward(forward_messages, stream_id)
                # 处理 bool 或 SendResult 返回值
                sent = result if isinstance(result, bool) else bool(result.get("sent", False)) if isinstance(result, dict) else bool(result)
                if sent:
                    return True
                self.ctx.logger.warning("SDK 合并转发返回 False，回退到 OneBot HTTP: stream_id=%s, result=%s", stream_id, result)
            except Exception as exc:
                self.ctx.logger.warning("SDK 合并转发发送异常，回退到 OneBot HTTP: %s", exc)

        # 回退到 OneBot HTTP
        try:
            return await send_group_forward(message, nodes, self.config.api)
        except Exception as exc:
            self.ctx.logger.warning("OneBot HTTP 合并转发也失败: %s", exc)
            return False

    @staticmethod
    def _read_file_as_base64(path: Path) -> str:
        """读取文件并返回 base64 编码字符串。"""
        with open(path, "rb") as f:
            return base64.b64encode(f.read()).decode()

    def _build_core_config(self) -> CorePluginConfig:
        data_dir = self._data_dir()
        enabled_platforms = []
        if self.config.parser.enable_bilibili:
            enabled_platforms.append("bilibili")
        if self.config.parser.enable_douyin:
            enabled_platforms.append("douyin")
        if self.config.parser.enable_xhs:
            enabled_platforms.append("xhs")
        if self.config.parser.enable_xiaoheihe:
            enabled_platforms.append("xiaoheihe")
        if self.config.parser.enable_acfun:
            enabled_platforms.append("acfun")
        if self.config.parser.enable_allcpp:
            enabled_platforms.append("allcpp")
        if self.config.parser.enable_instagram:
            enabled_platforms.append("instagram")
        if self.config.parser.enable_iwara:
            enabled_platforms.append("iwara")
        if self.config.parser.enable_kuaishou:
            enabled_platforms.append("kuaishou")
        if self.config.parser.enable_ncm:
            enabled_platforms.append("ncm")
        if self.config.parser.enable_nga:
            enabled_platforms.append("nga")
        if self.config.parser.enable_qzone:
            if self.config.more.qzone_confirm_thirdparty:
                enabled_platforms.append("qzone")
            else:
                self.ctx.logger.warning("QQ空间解析已启用但未开启 SnowLuma 服务确认（qzone_confirm_thirdparty=false），跳过QQ空间解析。QQ空间解析需通过 SnowLuma 获取登录态凭证，请在「更多设置」中开启 qzone_confirm_thirdparty 以表示知悉")
        if self.config.parser.enable_shipinhao:
            if self.config.more.shipinhao_confirm_thirdparty:
                enabled_platforms.append("shipinhao")
            else:
                self.ctx.logger.warning("微信视频号解析已启用但未开启第三方服务确认（shipinhao_confirm_thirdparty=false），跳过视频号解析。视频号解析需将分享链接发送到腾讯元宝(yuanbao.tencent.com)，请在「更多设置」中开启 shipinhao_confirm_thirdparty 以表示知悉")
        if self.config.parser.enable_tiktok:
            enabled_platforms.append("tiktok")
        if self.config.parser.enable_weibo:
            enabled_platforms.append("weibo")
        if self.config.parser.enable_youtube:
            enabled_platforms.append("youtube")
        if self.config.parser.enable_zhihu:
            enabled_platforms.append("zhihu")
        if self.config.parser.enable_pixiv:
            enabled_platforms.append("pixiv")
        if self.config.parser.enable_metube:
            if self.config.more.metube_confirm:
                enabled_platforms.append("metube")
            else:
                self.ctx.logger.warning("Metube 解析已启用但未开启 Metube 服务确认（metube_confirm=false），跳过 Metube 解析。请在「更多设置」中开启 metube_confirm 以表示知悉待解析链接将提交到你的 Metube 服务")
        use_proxy_platforms = []
        if self.config.network.proxy_bilibili:
            use_proxy_platforms.append("bilibili")
        if self.config.network.proxy_douyin:
            use_proxy_platforms.append("douyin")
        if self.config.network.proxy_xhs:
            use_proxy_platforms.append("xhs")
        if self.config.network.proxy_xiaoheihe:
            use_proxy_platforms.append("xiaoheihe")
        if self.config.network.proxy_acfun:
            use_proxy_platforms.append("acfun")
        if self.config.network.proxy_instagram:
            use_proxy_platforms.append("instagram")
        if self.config.network.proxy_iwara:
            use_proxy_platforms.append("iwara")
        if self.config.network.proxy_kuaishou:
            use_proxy_platforms.append("kuaishou")
        if self.config.network.proxy_ncm:
            use_proxy_platforms.append("ncm")
        if self.config.network.proxy_nga:
            use_proxy_platforms.append("nga")
        if self.config.network.proxy_shipinhao:
            use_proxy_platforms.append("shipinhao")
        if self.config.network.proxy_tiktok:
            use_proxy_platforms.append("tiktok")
        if self.config.network.proxy_weibo:
            use_proxy_platforms.append("weibo")
        if self.config.network.proxy_youtube:
            use_proxy_platforms.append("youtube")
        if self.config.network.proxy_zhihu:
            use_proxy_platforms.append("zhihu")
        if self.config.network.proxy_pixiv:
            use_proxy_platforms.append("pixiv")
        if self.config.network.proxy_allcpp:
            use_proxy_platforms.append("allcpp")
        if self.config.network.proxy_metube:
            use_proxy_platforms.append("metube")
        if self.config.network.proxy_qzone:
            use_proxy_platforms.append("qzone")
        return CorePluginConfig(
            data_dir=data_dir,
            cache_dir=self._runtime_dir(),
            enabled_platforms=enabled_platforms,
            proxy=(self.config.network.proxy or "").strip() or None,
            source_max_size=self.config.parser.source_max_size_mb,
            source_max_minute=self.config.parser.source_max_minutes,
            debounce_interval=self.config.parser.debounce_seconds,
            download_timeout=self.config.network.download_timeout,
            download_retry_times=self.config.network.download_retry_times,
            common_timeout=self.config.network.common_timeout,
            bilibili_cookies=self.config.cookies.bilibili,
            douyin_cookies=self.config.cookies.douyin,
            xhs_cookies=self.config.cookies.xhs,
            xiaoheihe_cookies=self.config.cookies.xiaoheihe,
            acfun_cookies=self.config.cookies.acfun,
            allcpp_cookies=self.config.cookies.allcpp,
            qzone_cookies=self.config.cookies.qzone,
            qzone_credential_source="snowluma",
            snowluma_http_url=f"http://{self.config.api.host}:{self.config.api.port}",
            snowluma_access_token=self.config.api.token,
            metube_url=self.config.parser.metube_url,
            instagram_cookies=self.config.cookies.instagram,
            iwara_cookies=self.config.cookies.iwara,
            kuaishou_cookies=self.config.cookies.kuaishou,
            ncm_cookies=self.config.cookies.ncm,
            nga_cookies=self.config.cookies.nga,
            shipinhao_cookies=self.config.cookies.shipinhao,
            tiktok_cookies=self.config.cookies.tiktok,
            tiktok_use_tikwm=self.config.more.tiktok_confirm_thirdparty,
            twitter_cookies=self.config.cookies.twitter,
            weibo_cookies=self.config.cookies.weibo,
            youtube_cookies=self.config.cookies.youtube,
            zhihu_cookies=self.config.cookies.zhihu,
            pixiv_cookies=self.config.cookies.pixiv,
            pixiv_encrypt_image_group=self.config.more.pixiv_encrypt_image_group,
            pixiv_encrypt_image_private=self.config.more.pixiv_encrypt_image_private,
            pixiv_use_forward=self.config.parser.pixiv_use_forward,
            use_proxy_platforms=use_proxy_platforms,
        )

    def _format_header(self, result: ParseResult) -> str:
        parts = [f"{result.platform.display_name}解析"]
        if result.author and result.author.name:
            parts.append(f"作者：{result.author.name}")
        if result.title:
            parts.append(f"标题：{self._truncate(result.title, 120)}")
        if result.text:
            parts.append(self._truncate(result.text, self.config.parser.max_text_chars))
        if result.extra_info:
            parts.append(str(result.extra_info))
        if result.url:
            parts.append(f"链接：{result.url}")
        return "\n".join(part for part in parts if part)

    @staticmethod
    def _is_video_only(contents: list[Any]) -> bool:
        """判断解析结果是否只包含视频，没有图片或文件。"""
        has_video = False
        for content in contents:
            if isinstance(content, (VideoContent, DynamicContent)):
                has_video = True
            elif isinstance(content, (ImageContent, GraphicsContent, FileContent)):
                return False
        return has_video

    def _flatten_contents(self, result: ParseResult) -> list[Any]:
        contents: list[Any] = []
        if result.send_groups:
            for group in result.send_groups:
                contents.extend(group.contents)
        else:
            contents.extend(result.contents)
        if result.repost:
            contents.extend(self._flatten_contents(result.repost))
        return contents

    def _message_source(self, message: dict[str, Any]) -> str:
        parts = [str(message.get("processed_plain_text", "") or "")]
        for seg in message.get("raw_message", []) or []:
            if not isinstance(seg, dict):
                continue
            data = seg.get("data", {})
            if isinstance(data, dict):
                for key in ("url", "source_url", "jumpUrl", "content"):
                    value = data.get(key)
                    if value:
                        parts.append(str(value))
        return "\n".join(parts)

    def _resolve_self_id(self, message: dict[str, Any]) -> str | None:
        """尽力解析机器人自身在当前平台的用户ID。"""
        message_info = message.get("message_info", {})
        if not isinstance(message_info, dict):
            message_info = {}
        candidate = message.get("self_id") or message_info.get("self_id")
        if candidate:
            return str(candidate)
        for key in ("bot_self_info", "self_info", "bot_info"):
            info = message_info.get(key)
            if isinstance(info, dict) and info.get("user_id"):
                return str(info["user_id"])
        bot_uin = str(self.config.api.bot_uin or "").strip()
        return bot_uin or None

    def _is_at_me(self, message: dict[str, Any]) -> bool:
        """判断本条消息是否 @ 了机器人。"""
        self_id = self._resolve_self_id(message)
        mentioned: set[str] = set()
        for seg in message.get("raw_message", []) or []:
            if not isinstance(seg, dict):
                continue
            stype = str(seg.get("type", "") or "").lower()
            data = seg.get("data", {}) if isinstance(seg.get("data"), dict) else {}
            if stype == "at":
                for key in ("qq", "user_id", "at_user_id"):
                    value = data.get(key)
                    if value is not None and str(value) not in ("all", "0"):
                        mentioned.add(str(value))
            text_value = data.get("text")
            if isinstance(text_value, str):
                mentioned.update(AT_TEXT_RE.findall(text_value))
        mentioned.update(AT_TEXT_RE.findall(str(message.get("processed_plain_text", "") or "")))
        if not self_id:
            # 无法确定自身ID时放行，避免误伤正常解析
            self.ctx.logger.debug("无法解析机器人自身ID，@检查放行: mentions=%s", mentioned)
            return True
        return self_id in mentioned

    async def _reply_source(self, message: dict[str, Any]) -> str:
        """找到 Reply 段并通过 OneBot get_msg 拉取被引用消息，返回其中可解析文本/URL。"""
        reply_id: str | None = None
        for seg in message.get("raw_message", []) or []:
            if not isinstance(seg, dict):
                continue
            stype = str(seg.get("type", "") or "").lower()
            if stype in ("reply", "quote"):
                data = seg.get("data", {}) if isinstance(seg.get("data"), dict) else {}
                for key in ("id", "reply_to", "message_id"):
                    value = data.get(key)
                    if value:
                        reply_id = str(value)
                        break
            if reply_id:
                break
        if not reply_id:
            return ""
        chain = await get_message(reply_id, self.config.api)
        if not chain:
            return ""
        parts: list[str] = []
        for seg in chain:
            if not isinstance(seg, dict):
                continue
            data = seg.get("data", {}) if isinstance(seg.get("data"), dict) else {}
            stype = str(seg.get("type", "") or "").lower()
            if stype == "text":
                value = data.get("text")
                if value:
                    parts.append(str(value))
            else:
                for key in ("url", "source_url", "jumpUrl", "content"):
                    value = data.get(key)
                    if value:
                        parts.append(str(value))
        return "\n".join(parts)

    def _extract_urls(self, text: str) -> list[str]:
        seen: set[str] = set()
        urls: list[str] = []
        for match in URL_RE.finditer(text):
            url = match.group(0).rstrip(".,，。!！?？")
            if url not in seen:
                seen.add(url)
                urls.append(url)
        return urls

    def _is_allowed_group(self, message: dict[str, Any]) -> bool:
        group_id = self._get_group_id(message)
        if not group_id:
            return True
        whitelist = [str(item) for item in self.config.parser.group_whitelist if str(item).strip()]
        return not whitelist or group_id in whitelist

    def _claim_link(self, session_id: str, url: str) -> bool:
        """占用待解析链接：正在处理或成功后冷却期内返回 False。

        与旧实现不同，冷却时间在解析发送成功后才开始计算，
        解析或发送失败时立即释放，允许重新尝试。
        """
        key = (session_id, url)
        now = time.time()
        for old_key, old_expires in list(self._recent.items()):
            if old_expires < now:
                self._recent.pop(old_key, None)
        if key in self._inflight or self._recent.get(key, 0) > now:
            return False
        self._inflight.add(key)
        return True

    def _release_link(self, session_id: str, url: str, *, success: bool) -> None:
        key = (session_id, url)
        self._inflight.discard(key)
        if not success:
            return
        interval = int(self.config.parser.debounce_seconds)
        if interval > 0:
            self._recent[key] = time.time() + interval

    def _group_or_user_id(self, message: dict[str, Any]) -> str | None:
        return self._get_group_id(message) or self._get_user_id(message)

    @staticmethod
    def _truncate(text: str, max_chars: int) -> str:
        text = str(text or "").strip()
        if len(text) <= max_chars:
            return text
        return text[: max(0, max_chars - 1)].rstrip() + "…"

    @staticmethod
    def _path_from_file_segment(segment: dict[str, Any]) -> Path:
        file_value = str(segment.get("data", {}).get("file", ""))
        if file_value.startswith("file://"):
            parsed = urllib.parse.urlparse(file_value)
            return Path(urllib.request.url2pathname(parsed.path))
        return Path(file_value)

    @staticmethod
    def _get_group_id(message: dict[str, Any]) -> str | None:
        message_info = message.get("message_info", {})
        group_info = message_info.get("group_info") if isinstance(message_info, dict) else None
        group_id = group_info.get("group_id") if isinstance(group_info, dict) else None
        return str(group_id) if group_id else None

    def _get_user_id(self, kwargs: dict[str, Any]) -> str | None:
        user_id = str(kwargs.get("user_id", "") or "")
        if user_id:
            return user_id
        message = kwargs.get("message", {}) or {}
        message_info = message.get("message_info", {}) if isinstance(message, dict) else {}
        user_info = message_info.get("user_info", {}) if isinstance(message_info, dict) else {}
        user_id = user_info.get("user_id") if isinstance(user_info, dict) else None
        return str(user_id) if user_id else None

    def _get_bilibili_parser(self) -> BilibiliParser | None:
        for parser in self._parsers:
            if isinstance(parser, BilibiliParser):
                return parser
        return None

    def _is_admin(self, user_id: str) -> bool:
        admin_qqs = [str(qq).strip() for qq in self.config.plugin.admin_qqs if str(qq).strip()]
        return user_id in admin_qqs

    @Command("open_parser", pattern=r"^开启解析$")
    async def open_parser(self, **kwargs):
        """开启当前会话的解析（仅管理员）"""
        stream_id = str(kwargs.get("stream_id", "") or "")
        user_id = self._get_user_id(kwargs) or ""
        if not self._is_admin(user_id):
            await self._send_text_safe("权限不足，只有管理员可以执行此命令", stream_id)
            return True, "权限不足", 2
        if stream_id and stream_id in self._blacklist:
            self._blacklist.remove(stream_id)
            await self._send_text_safe("当前会话的解析已开启", stream_id)
        else:
            await self._send_text_safe("当前会话的解析本来就是开启的", stream_id)
        return True, "已处理", 2

    @Command("close_parser", pattern=r"^关闭解析$")
    async def close_parser(self, **kwargs):
        """关闭当前会话的解析（仅管理员）"""
        stream_id = str(kwargs.get("stream_id", "") or "")
        user_id = self._get_user_id(kwargs) or ""
        if not self._is_admin(user_id):
            await self._send_text_safe("权限不足，只有管理员可以执行此命令", stream_id)
            return True, "权限不足", 2
        if stream_id and stream_id not in self._blacklist:
            self._blacklist.add(stream_id)
            await self._send_text_safe("当前会话的解析已关闭", stream_id)
        else:
            await self._send_text_safe("当前会话的解析本来就是关闭的", stream_id)
        return True, "已处理", 2

    @Command("login_bilibili", pattern=r"^(登录B站|blogin|登录b站)$")
    async def login_bilibili(self, **kwargs):
        """扫码登录B站（仅管理员）"""
        stream_id = str(kwargs.get("stream_id", "") or "")
        user_id = self._get_user_id(kwargs) or ""
        if not self._is_admin(user_id):
            await self._send_text_safe("权限不足，只有管理员可以执行此命令", stream_id)
            return True, "权限不足", 2
        parser = self._get_bilibili_parser()
        if not parser:
            await self._send_text_safe("B站解析器未启用，请在配置中启用 bilibili 平台", stream_id)
            return True, "B站解析器未启用", 2
        try:
            qrcode = await parser.login.login_with_qrcode()
            import base64
            qrcode_b64 = base64.b64encode(qrcode).decode()
            await self._send_image_safe(qrcode_b64, stream_id)
            async for msg in parser.login.check_qr_state():
                await self._send_text_safe(msg, stream_id)
            return True, "登录流程已完成", 2
        except Exception as exc:
            self.ctx.logger.warning("B站登录失败: %s", exc)
            await self._send_text_safe(f"登录失败: {exc}", stream_id)
            return True, f"登录失败: {exc}", 2

    @Command("login_xiaoheihe", pattern=r"^(登录小黑盒|登录黑盒)$")
    async def login_xiaoheihe(self, **kwargs):
        """扫码登录小黑盒（仅管理员）"""
        stream_id = str(kwargs.get("stream_id", "") or "")
        user_id = self._get_user_id(kwargs) or ""
        if not self._is_admin(user_id):
            await self._send_text_safe("权限不足，只有管理员可以执行此命令", stream_id)
            return True, "权限不足", 2

        parser = next(
            (p for p in self._parsers if p.platform.name == "xiaoheihe"), None
        )
        login_flow = getattr(parser, "login_flow", None) if parser else None
        if login_flow is None:
            await self._send_text_safe(
                "小黑盒解析器未启用，或当前版本不支持扫码登录", stream_id
            )
            return True, "小黑盒解析器不可用", 2

        from .core.v2.models import LoginEvent, LoginStatus

        stop_status = {
            LoginStatus.EXPIRED,
            LoginStatus.TIMEOUT,
            LoginStatus.FAILED,
            LoginStatus.CREDENTIALS_REJECTED,
            LoginStatus.VERIFICATION_REQUIRED,
            LoginStatus.BROWSER_COOKIE_REQUIRED,
        }
        try:
            async for event in login_flow():
                if isinstance(event, LoginEvent):
                    if event.status == LoginStatus.QR_READY and event.qr_code:
                        await self._send_image_safe(
                            base64.b64encode(event.qr_code).decode(), stream_id
                        )
                        await self._send_text_safe(
                            "请使用小黑盒 App 扫描上方二维码登录", stream_id
                        )
                    else:
                        await self._send_text_safe(
                            self._login_status_text("小黑盒", event.status), stream_id
                        )
                    if event.status in stop_status:
                        break
                else:
                    path = self._save_login_cookies("xiaoheihe", event.cookies)
                    await self._send_text_safe(
                        f"小黑盒登录成功，Cookie 已保存为 {path.name}", stream_id
                    )
                    break
            return True, "登录流程已完成", 2
        except Exception as exc:
            self.ctx.logger.warning("小黑盒登录失败: %s", exc)
            await self._send_text_safe(f"小黑盒登录失败：{exc}", stream_id)
            return True, f"登录失败: {exc}", 2

    @staticmethod
    def _login_status_text(display_name: str, status: Any) -> str:
        """把登录状态映射成用户可读的中文提示。"""
        from .core.v2.models import LoginStatus

        messages = {
            LoginStatus.QR_READY: "请扫描二维码登录",
            LoginStatus.SCANNED: f"已扫码，请在{display_name} App 中确认登录",
            LoginStatus.SUCCESS: f"{display_name}登录成功",
            LoginStatus.EXPIRED: "二维码已过期，请重新发送登录命令",
            LoginStatus.TIMEOUT: "登录超时，请重新发送登录命令",
            LoginStatus.FAILED: f"{display_name}登录失败，请稍后重试",
            LoginStatus.CREDENTIALS_REJECTED: "平台未返回有效凭据，请重新扫码",
            LoginStatus.VERIFICATION_REQUIRED: "平台要求完成额外验证，请在 App 内完成后再试",
            LoginStatus.BROWSER_COOKIE_REQUIRED: "该登录方式需要浏览器 Cookie，请手动填写配置",
            LoginStatus.BUSY: "已有登录流程在进行，请稍后再试",
        }
        return messages.get(status, f"{display_name}登录状态：{status}")

    def _save_login_cookies(self, platform: str, cookie_header: str) -> Path:
        """把扫码登录得到的 Cookie 写入插件数据目录。"""
        cookie_dir = self._data_dir() / "cookies"
        cookie_dir.mkdir(parents=True, exist_ok=True)
        path = cookie_dir / f"{platform}_saved_cookies.txt"
        path.write_text(cookie_header.strip() + "\n", encoding="utf-8")
        return path


def create_plugin() -> MultiPlatformParserPlugin:
    return MultiPlatformParserPlugin()
