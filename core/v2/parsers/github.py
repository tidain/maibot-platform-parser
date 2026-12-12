"""Render preview cards for public GitHub repository links."""

from re import Match, fullmatch
from typing import ClassVar
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError
from ..models import ImageContent, ParseResult, Platform, SendGroup
from ..utils.url import is_trusted_https_url
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle


class GitHubParser(BaseParser):
    """Fetch the public OpenGraph card for a repository homepage."""

    platform: ClassVar[Platform] = Platform("github", "GitHub")
    REPOSITORY_PATTERN = (
        r"(?<![\w.@/-])https://github\.com/(?P<owner>[A-Za-z0-9][A-Za-z0-9-]{0,38})/"
        r"(?P<repo>[A-Za-z0-9_.-]{1,100})/?(?=$|[\s?#<>\])，。！？])"
    )

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    @handle("github.com/", REPOSITORY_PATTERN)
    async def _parse_repository(self, searched: Match[str]) -> ParseResult:
        owner, repo = searched.group("owner", "repo")
        if owner.casefold() in {
            "orgs",
            "users",
            "settings",
            "topics",
            "collections",
            "features",
            "marketplace",
            "sponsors",
            "apps",
        } or repo in {".", ".."}:
            raise ContentUnavailableError("链接不是 GitHub 仓库主页")
        url = f"https://github.com/{owner}/{repo}"
        html, final_url = await fetch_public_page(self.session, url, ("github.com",))
        if (repo_match := fullmatch(self.REPOSITORY_PATTERN, final_url)) is None:
            raise ContentUnavailableError("链接不是 GitHub 仓库主页")
        image = BeautifulSoup(html, "html.parser").find("meta", property="og:image")
        source = image.get("content") if image else None
        if isinstance(source, str):
            image_url = urljoin(final_url, source)
            if is_trusted_https_url(
                image_url, ("githubassets.com", "githubusercontent.com")
            ):
                preview = ImageContent(
                    self.downloader.download(image_url, default_suffix=".jpg")
                )
                return self.result(
                    url=final_url,
                    title=f"{repo_match['owner']}/{repo_match['repo']}",
                    contents=[preview],
                    send_groups=[SendGroup(contents=[preview], render_card=False)],
                )
        raise ContentUnavailableError("GitHub 未返回仓库预览卡片")
