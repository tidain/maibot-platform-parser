"""Preview public GitLab.com projects and issues."""

import json
from datetime import datetime
from re import Match
from typing import ClassVar
from urllib.parse import quote

from ..exception import ContentUnavailableError
from ..models import Author, ParseResult, Platform
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle


class GitLabParser(BaseParser):
    """Read public projects and issues, including nested namespaces."""

    platform: ClassVar[Platform] = Platform("gitlab", "GitLab")
    SEGMENT = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}"
    PROJECT_PATTERN = (
        rf"(?<![\w.@/-])https?://gitlab\.com/(?P<project>{SEGMENT}(?:/{SEGMENT}){{1,19}})"
        r"(?:/-/(?P<kind>issues|work_items)/(?P<iid>[1-9]\d{0,18}))?/?"
        r"(?=$|[\s?#<>\])，。！？])"
    )

    @handle("gitlab.com/", PROJECT_PATTERN)
    async def _parse_link(self, searched: Match[str]) -> ParseResult:
        """Verify a public project and optionally preview an issue by its IID.

        Args:
            searched: The matched project or issue URL.

        Returns:
            The public project or issue preview.
        """
        path, kind, iid = searched.group("project", "kind", "iid")
        if path.split("/")[0].casefold() in {
            "admin",
            "api",
            "dashboard",
            "explore",
            "groups",
            "help",
            "oauth",
            "projects",
            "public",
            "search",
            "snippets",
            "users",
        }:
            raise ContentUnavailableError("链接不是 GitLab 项目或 Issue")
        api = "https://gitlab.com/api/v4/projects"
        raw, _ = await fetch_public_page(
            self.session, f"{api}/{quote(path, safe='')}", ("gitlab.com",)
        )
        project = json.loads(raw)
        project_id = project.get("id")
        name = project.get("path_with_namespace") or ""
        url = f"https://gitlab.com/{name}"
        if (
            name.casefold() != path.casefold()
            or not isinstance(project_id, int)
            or project_id <= 0
            or project.get("visibility") != "public"
            or project.get("web_url") != url
        ):
            raise ContentUnavailableError("GitLab 项目不存在或无法公开访问")
        if iid:
            raw, _ = await fetch_public_page(
                self.session, f"{api}/{project_id}/issues/{iid}", ("gitlab.com",)
            )
            issue = json.loads(raw)
            issue_url = issue.get("web_url")
            if (
                str(issue.get("iid")) != iid
                or issue.get("project_id") != project_id
                or issue.get("confidential") is not False
                or issue.get("issue_type", "issue" if kind == "issues" else "")
                != "issue"
                or issue_url
                not in (f"{url}/-/issues/{iid}", f"{url}/-/work_items/{iid}")
                or not issue.get("title")
            ):
                raise ContentUnavailableError("GitLab Issue 不存在或无法公开访问")
            user = issue.get("author") or {}
            author = user.get("name") or user.get("username")
            created = issue.get("created_at")
            return self.result(
                url=issue_url,
                title=f"{name} #{iid} · {issue['title']}",
                author=Author(author) if author else None,
                text=issue.get("description") or "",
                timestamp=int(datetime.fromisoformat(created).timestamp())
                if created
                else None,
                extra={"info": issue.get("state")},
            )
        return self.result(
            url=url,
            title=name,
            text=project.get("description") or "",
            extra={
                "info": f"收藏 {project.get('star_count', 0)} · Fork {project.get('forks_count', 0)}"
            },
        )
