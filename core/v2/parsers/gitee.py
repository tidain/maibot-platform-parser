"""Preview public Gitee repositories and issues."""

import json
from datetime import datetime
from re import Match
from typing import ClassVar

from ..exception import ContentUnavailableError
from ..models import Author, ParseResult, Platform
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle


class GiteeParser(BaseParser):
    """Read public repository and issue metadata from the Gitee API."""

    platform: ClassVar[Platform] = Platform("gitee", "Gitee")
    REPOSITORY_PATTERN = (
        r"(?<![\w.@/-])https?://gitee\.com/"
        r"(?P<repo>[A-Za-z0-9_][\w.-]{0,99}/[A-Za-z0-9_][\w.-]{0,99})"
        r"(?:/issues/(?P<issue>I[A-Z0-9]{1,15}))?/?(?=$|[\s?#<>\])，。！？])"
    )

    @handle("gitee.com/", REPOSITORY_PATTERN)
    async def _parse_link(self, searched: Match[str]) -> ParseResult:
        """Verify repository visibility before previewing a repository or issue.

        Args:
            searched: The matched repository or issue URL.

        Returns:
            The public repository or issue preview.
        """
        path, number = searched.group("repo", "issue")
        if path.split("/")[0].casefold() in {
            "api",
            "enterprises",
            "explore",
            "gists",
            "help",
            "organizations",
            "packages",
            "search",
            "settings",
            "users",
        }:
            raise ContentUnavailableError("链接不是 Gitee 仓库或 Issue")
        endpoint = f"https://gitee.com/api/v5/repos/{path}"
        raw, _ = await fetch_public_page(self.session, endpoint, ("gitee.com",))
        repo = json.loads(raw)
        repo_id = repo.get("id")
        name = repo.get("full_name") or ""
        url = f"https://gitee.com/{name}"
        if (
            name.casefold() != path.casefold()
            or not isinstance(repo_id, int)
            or repo_id <= 0
            or repo.get("public") is not True
            or repo.get("private") is not False
            or repo.get("html_url") not in {url, f"{url}.git"}
        ):
            raise ContentUnavailableError("Gitee 仓库不存在或无法公开访问")
        if number:
            raw, _ = await fetch_public_page(
                self.session, f"{endpoint}/issues/{number}", ("gitee.com",)
            )
            issue = json.loads(raw)
            issue_url = f"{url}/issues/{number}"
            if (
                issue.get("number") != number
                or (issue.get("repository") or {}).get("id") != repo_id
                or issue.get("html_url") != issue_url
                or issue.get("private")
                or issue.get("confidential")
                or not issue.get("title")
            ):
                raise ContentUnavailableError("Gitee Issue 不存在或无法公开访问")
            user = (issue.get("user") or {}).get("login")
            created = issue.get("created_at")
            return self.result(
                url=issue_url,
                title=f"{name} #{number} · {issue['title']}",
                author=Author(user) if user else None,
                text=issue.get("body") or "",
                timestamp=int(datetime.fromisoformat(created).timestamp())
                if created
                else None,
                extra={"info": issue.get("state")},
            )
        stats = f"收藏 {repo.get('stargazers_count', 0)} · Fork {repo.get('forks_count', 0)}"
        extra = " · ".join(
            filter(None, (repo.get("language"), repo.get("license"), stats))
        )
        return self.result(
            url=url,
            title=name,
            text=repo.get("description") or "",
            extra={"info": extra},
        )
