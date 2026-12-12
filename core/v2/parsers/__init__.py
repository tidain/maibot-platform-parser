"""上游 v2 解析器注册表（增量移植部分）。"""

from .base import BaseParser
from .cnblogs import CNBlogsParser
from .csdn import CSDNParser
from .douban import DoubanParser
from .fanqie import FanqieParser
from .gitee import GiteeParser
from .github import GitHubParser
from .gitlab import GitLabParser
from .hupu import HupuParser
from .linuxdo import LinuxDoParser
from .miyoushe import MiyousheParser
from .qqchannel import QQChannelParser
from .steam import SteamParser
from .taptap import TapTapParser
from .tieba import TiebaParser
from .toutiao import ToutiaoParser
from .v2ex import V2EXParser
from .wechat_article import WeChatArticleParser
from .weishi import WeishiParser
from .x import XParser
from .xiaohongshu import XiaohongshuParser
from .xiaoheihe import XiaoheiheParser

__all__ = [
    "BaseParser",
    "CNBlogsParser",
    "CSDNParser",
    "DoubanParser",
    "FanqieParser",
    "GiteeParser",
    "GitHubParser",
    "GitLabParser",
    "HupuParser",
    "LinuxDoParser",
    "MiyousheParser",
    "QQChannelParser",
    "SteamParser",
    "TapTapParser",
    "TiebaParser",
    "ToutiaoParser",
    "V2EXParser",
    "WeChatArticleParser",
    "WeishiParser",
    "XParser",
    "XiaohongshuParser",
    "XiaoheiheParser",
]
