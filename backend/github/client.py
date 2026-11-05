import base64
import os
from typing import Any

import httpx
from ..logging_config import logger, traced
from ..errors import AppError

from ..models import DirectoryContents, DirectoryEntry, FileContent, RepositoryMetadata
from ..repository_urls import ParsedRepositoryUrl
from .pr_models import (
    PullRequestComment, PullRequestCommit, PullRequestDetails, PullRequestEvidencePage,
    PullRequestFile, PullRequestFilePatch, PullRequestReview,
)
from .auth import request_github_token


class GitHubClient:
    """Small, read-only wrapper around the GitHub REST API."""

    _BASE_URL = "https://api.github.com"
    _DIRECTORY_ENTRY_LIMIT = 500
    _MAX_FILE_CONTENT_BYTES = 1_000_000
    _PR_PAGE_SIZE = 100
    _PR_FILE_LIMIT = 3000  # GitHub's limit for the list PR files endpoint.
    _MAX_PATCH_CHARS = 20_000
    _MAX_PR_BODY_CHARS = 8_000
    _MAX_MESSAGE_CHARS = 1_000
    _MAX_COMMENT_CHARS = 2_000
    _ISSUE_PAGE_SIZE = 20

    def __init__(self) -> None:
        token = request_github_token() or os.getenv("GITHUB_TOKEN")
        self._authenticated = bool(token)
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "RepoPilot",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"

        self._client = httpx.AsyncClient(
            base_url=self._BASE_URL,
            headers=headers,
            timeout=httpx.Timeout(10.0),
        )

    async def __aenter__(self) -> "GitHubClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self._client.aclose()

    @traced("github.request")
    async def _get(self, endpoint: str, *, params: dict[str, str | int] | None = None) -> Any:
        """Handle transport, HTTP status and JSON decoding in one place."""
        try:
            if params:
                response = await self._client.get(endpoint, params=params)
            else:
                response = await self._client.get(endpoint)
        except httpx.HTTPError as error:
            raise AppError("GitHub could not be reached. Please try again later.") from error
        logger.log(30 if response.status_code >= 400 else 20, "github.response", extra={"fields": {
            "status_code": response.status_code,
            "rate_limit_remaining": response.headers.get("x-ratelimit-remaining"),
        }})
        if response.status_code == 404:
            if self._authenticated:
                detail = (
                    "GitHub could not find or access this repository resource. Verify the "
                    "repository URL, path, or identifier. If the repository is private, check "
                    "that the GitHub token is valid and has read access to it."
                )
            else:
                detail = (
                    "GitHub could not find or access this repository resource. Verify the "
                    "repository URL, path, or identifier. If the repository is private, attach "
                    "a GitHub personal access token with read access."
                )
            raise AppError(detail, status_code=404)
        if response.status_code == 429 or (
            response.status_code == 403
            and (response.headers.get("x-ratelimit-remaining") == "0"
                 or "retry-after" in response.headers)
        ):
            raise AppError("GitHub API rate limit is exhausted. Try again later.", status_code=429)
        if response.status_code != 200:
            raise AppError("GitHub could not complete the request. Please try again later.")
        try:
            return response.json()
        except ValueError as error:
            raise AppError("GitHub returned an unreadable response.") from error

    async def get_repository_metadata(
        self, repository: ParsedRepositoryUrl
    ) -> RepositoryMetadata:
        data = await self._get(f"/repos/{repository.owner}/{repository.repository}")
        return RepositoryMetadata(
            owner=data["owner"]["login"],
            name=data["name"],
            full_name=data["full_name"],
            description=data.get("description"),
            default_branch=data["default_branch"],
            visibility=data.get("visibility") or ("private" if data["private"] else "public"),
            is_archived=data["archived"],
            repository_url=data["html_url"],
            api_url=data["url"],
            updated_at=data["updated_at"],
            size_kb=data["size"],
        )

    async def get_directory_contents(
        self, repository: ParsedRepositoryUrl, path: str = ""
    ) -> DirectoryContents:
        normalized_path = self._normalize_directory_path(path)
        endpoint = f"/repos/{repository.owner}/{repository.repository}/contents"
        if normalized_path:
            endpoint = f"{endpoint}/{normalized_path}"

        data = await self._get(endpoint)
        if not isinstance(data, list):
            raise AppError("The selected path is not a directory.", status_code=422)

        entries = [self._to_directory_entry(item) for item in data]
        entries.sort(key=lambda entry: (entry.entry_type != "directory", entry.path.lower()))
        is_truncated = len(entries) > self._DIRECTORY_ENTRY_LIMIT
        return DirectoryContents(
            path=normalized_path,
            entries=entries[: self._DIRECTORY_ENTRY_LIMIT],
            is_truncated=is_truncated,
        )

    async def get_file_content(
        self, repository: ParsedRepositoryUrl, path: str, *, ref: str | None = None
    ) -> FileContent:
        normalized_path = self._normalize_file_path(path)
        endpoint = f"/repos/{repository.owner}/{repository.repository}/contents/{normalized_path}"

        if ref is not None:
            self._validate_commit_sha(ref)
        data = await self._get(endpoint, params={"ref": ref}) if ref else await self._get(endpoint)
        if not isinstance(data, dict) or data.get("type") != "file":
            return FileContent(
                path=normalized_path,
                size_bytes=None,
                content=None,
                content_status="not_a_file",
            )

        size_bytes = data.get("size")
        if not isinstance(size_bytes, int):
            raise AppError("GitHub returned a file without a valid size.")
        if size_bytes > self._MAX_FILE_CONTENT_BYTES:
            return FileContent(
                path=normalized_path, size_bytes=size_bytes,
                content=None, content_status="too_large",
            )

        encoded_content = data.get("content")
        if not isinstance(encoded_content, str) or data.get("encoding") != "base64":
            raise AppError("GitHub did not return readable file content.")
        try:
            # GitHub wraps base64 in newlines; validate after removing whitespace.
            raw_content = base64.b64decode("".join(encoded_content.split()), validate=True)
        except ValueError as error:
            raise AppError("GitHub returned invalid file encoding.") from error
        try:
            content = raw_content.decode("utf-8")
        except UnicodeDecodeError:
            return FileContent(
                path=normalized_path, size_bytes=size_bytes,
                content=None, content_status="binary",
            )
        return FileContent(
            path=normalized_path, size_bytes=size_bytes,
            content=content, content_status="available",
        )

    @staticmethod
    def _pr_endpoint(repository: ParsedRepositoryUrl, number: int) -> str:
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise AppError("Pull request number must be a positive integer.", status_code=422)
        return f"/repos/{repository.owner}/{repository.repository}/pulls/{number}"

    @staticmethod
    def _page_params(page: int) -> dict[str, int]:
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise AppError("Page must be a positive integer.", status_code=422)
        return {"page": page, "per_page": GitHubClient._PR_PAGE_SIZE}

    @staticmethod
    def _issue_endpoint(repository: ParsedRepositoryUrl, number: int) -> str:
        if type(number) is not int or number < 1:
            raise AppError("Issue number must be a positive integer.", status_code=422)
        return f"/repos/{repository.owner}/{repository.repository}/issues/{number}"

    @staticmethod
    def _issue_page_params(page: int) -> dict[str, int]:
        if type(page) is not int or not 1 <= page <= 1000:
            raise AppError("Issue evidence page must be between 1 and 1000.", status_code=422)
        return {"page": page, "per_page": GitHubClient._ISSUE_PAGE_SIZE}

    async def get_issue(self, repository: ParsedRepositoryUrl, number: int) -> dict[str, Any]:
        data = await self._get(self._issue_endpoint(repository, number))
        if data.get("pull_request"):
            raise AppError(f"#{number} is a pull request, not an issue.", status_code=422)
        body = data.get("body") or ""
        return {
            "number": data["number"], "title": data["title"],
            "state": data["state"], "state_reason": data.get("state_reason"),
            "body": body[:self._MAX_PR_BODY_CHARS],
            "body_truncated": len(body) > self._MAX_PR_BODY_CHARS,
            "author_username": (data.get("user") or {}).get("login"),
            "closed_by_username": (data.get("closed_by") or {}).get("login"),
            "closed_at": data.get("closed_at"), "comments_count": data.get("comments", 0),
            "url": data["html_url"],
        }

    async def list_issue_comments(
        self, repository: ParsedRepositoryUrl, number: int, page: int = 1,
    ) -> dict[str, Any]:
        data = await self._get(
            self._issue_endpoint(repository, number) + "/comments",
            params=self._issue_page_params(page),
        )
        if not isinstance(data, list):
            raise AppError("GitHub returned invalid issue comments.")
        return {
            "page": page, "next_page": page + 1 if len(data) == self._ISSUE_PAGE_SIZE and page < 1000 else None,
            "coverage_limited": len(data) == self._ISSUE_PAGE_SIZE and page == 1000,
            "items": [{
                "username": (item.get("user") or {}).get("login"),
                "author_association": item.get("author_association"),
                "body": (item.get("body") or "")[:1_000],
                "body_truncated": len(item.get("body") or "") > 1_000,
                "created_at": item.get("created_at"), "url": item.get("html_url"),
            } for item in data],
        }

    async def list_issue_timeline(
        self, repository: ParsedRepositoryUrl, number: int, page: int = 1,
    ) -> dict[str, Any]:
        data = await self._get(
            self._issue_endpoint(repository, number) + "/timeline",
            params=self._issue_page_params(page),
        )
        if not isinstance(data, list):
            raise AppError("GitHub returned invalid issue timeline events.")
        items = []
        for item in data:
            source = (item.get("source") or {}).get("issue") or {}
            items.append({
                "event": item.get("event"), "created_at": item.get("created_at"),
                "actor_username": (item.get("actor") or {}).get("login"),
                "commit_id": item.get("commit_id"),
                "commit_url": item.get("commit_url"),
                "source_number": source.get("number"),
                "source_is_pull_request": bool(source.get("pull_request")),
                "source_url": source.get("html_url"),
            })
        return {
            "page": page, "next_page": page + 1 if len(data) == self._ISSUE_PAGE_SIZE and page < 1000 else None,
            "coverage_limited": len(data) == self._ISSUE_PAGE_SIZE and page == 1000,
            "items": items,
        }

    async def get_pull_request(
        self, repository: ParsedRepositoryUrl, number: int
    ) -> PullRequestDetails:
        data = await self._get(self._pr_endpoint(repository, number))
        body = data.get("body")
        return PullRequestDetails(
            number=data["number"], title=data["title"],
            body=body[:self._MAX_PR_BODY_CHARS] if body is not None else None,
            body_truncated=len(body or "") > self._MAX_PR_BODY_CHARS,
            state=data["state"], draft=data.get("draft", False),
            merged=data.get("merged_at") is not None, merged_at=data.get("merged_at"),
            author_username=(data.get("user") or {}).get("login"),
            base_ref=data["base"]["ref"], base_sha=data["base"]["sha"],
            head_ref=data["head"]["ref"], head_sha=data["head"]["sha"],
            commit_count=data["commits"], changed_file_count=data["changed_files"],
            additions=data["additions"], deletions=data["deletions"], url=data["html_url"],
        )

    async def list_repository_commits(
        self, repository: ParsedRepositoryUrl, branch: str, *, limit: int = 50
    ) -> list[dict[str, str]]:
        """Return recent commits on one branch, without loading their diffs."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise AppError("Commit page size must be between 1 and 100.", status_code=422)
        data = await self._get(
            f"/repos/{repository.owner}/{repository.repository}/commits",
            params={"sha": branch, "per_page": limit, "page": 1},
        )
        return [{"sha": item["sha"], "url": item["html_url"]} for item in data]

    @staticmethod
    def _validate_commit_sha(sha: str) -> None:
        if not isinstance(sha, str) or not 7 <= len(sha) <= 64 or any(
            char not in "0123456789abcdefABCDEF" for char in sha
        ):
            raise AppError("Commit SHA must be hexadecimal (7-64 characters).", status_code=422)

    async def get_commit_details(
        self, repository: ParsedRepositoryUrl, sha: str
    ) -> dict[str, Any]:
        self._validate_commit_sha(sha)
        data = await self._get(f"/repos/{repository.owner}/{repository.repository}/commits/{sha}")
        message = data["commit"]["message"]
        return {
            "sha": data["sha"], "url": data["html_url"],
            "message": message[:self._MAX_MESSAGE_CHARS],
            "message_truncated": len(message) > self._MAX_MESSAGE_CHARS,
            "author_username": (data.get("author") or {}).get("login"),
            "author_name": (data["commit"].get("author") or {}).get("name"),
            "committer_username": (data.get("committer") or {}).get("login"),
            "authored_at": (data["commit"].get("author") or {}).get("date"),
            "parents": [parent["sha"] for parent in data.get("parents", [])],
            "stats": data.get("stats"),
        }

    async def get_commit_files_page(
        self, repository: ParsedRepositoryUrl, sha: str, page: int = 1
    ) -> tuple[list[dict[str, Any]], bool]:
        """Fetch one normalized page of changed files; a full page may have a successor."""
        self._validate_commit_sha(sha)
        if type(page) is not int or not 1 <= page <= 30:
            raise AppError("Commit file page must be between 1 and 30.", status_code=422)
        data = await self._get(
            f"/repos/{repository.owner}/{repository.repository}/commits/{sha}",
            params={"page": page, "per_page": 100},
        )
        files = [{
            "path": item["filename"],
            "status": item.get("status"),
            "previous_path": item.get("previous_filename"),
            "additions": item.get("additions"),
            "deletions": item.get("deletions"),
            "patch": item.get("patch") if isinstance(item.get("patch"), str) else None,
            "url": item.get("blob_url") or data["html_url"],
        } for item in data["files"]]
        return files, len(files) == 100

    async def list_pull_request_commits(
        self, repository: ParsedRepositoryUrl, number: int, page: int = 1
    ) -> PullRequestEvidencePage:
        data = await self._get(
            f"{self._pr_endpoint(repository, number)}/commits", params=self._page_params(page)
        )
        items = [PullRequestCommit(
            sha=item["sha"], url=item["html_url"],
            author_username=(item.get("author") or {}).get("login"),
            author_name=(item.get("commit", {}).get("author") or {}).get("name"),
            committer_username=(item.get("committer") or {}).get("login"),
            committer_name=(item.get("commit", {}).get("committer") or {}).get("name"),
            authored_at=(item.get("commit", {}).get("author") or {}).get("date"),
            message=item["commit"]["message"][:self._MAX_MESSAGE_CHARS],
            message_truncated=len(item["commit"]["message"]) > self._MAX_MESSAGE_CHARS,
        ) for item in data]
        return PullRequestEvidencePage(
            pull_request_number=number, kind="commits", page=page,
            per_page=self._PR_PAGE_SIZE,
            next_page=page + 1 if len(items) == self._PR_PAGE_SIZE else None,
            items=items,
        )

    async def _pr_files(
        self, repository: ParsedRepositoryUrl, number: int, page: int
    ) -> list[dict[str, Any]]:
        self._page_params(page)
        if page > self._PR_FILE_LIMIT // self._PR_PAGE_SIZE:
            raise AppError("GitHub exposes at most 3,000 files for a pull request.", status_code=422)
        return await self._get(
            f"{self._pr_endpoint(repository, number)}/files", params=self._page_params(page)
        )

    async def list_pull_request_files(
        self, repository: ParsedRepositoryUrl, number: int, page: int = 1
    ) -> PullRequestEvidencePage:
        data = await self._pr_files(repository, number, page)
        items = [PullRequestFile(
            path=item["filename"], previous_path=item.get("previous_filename"),
            status=item["status"], additions=item["additions"],
            deletions=item["deletions"], changes=item["changes"],
            blob_sha=item["sha"], url=item["blob_url"],
            patch_available=isinstance(item.get("patch"), str),
        ) for item in data]
        next_page = page + 1 if len(items) == self._PR_PAGE_SIZE and page * self._PR_PAGE_SIZE < self._PR_FILE_LIMIT else None
        at_provider_limit = page * self._PR_PAGE_SIZE >= self._PR_FILE_LIMIT and len(items) == self._PR_PAGE_SIZE
        provider_limit_reached = (
            (await self.get_pull_request(repository, number)).changed_file_count > self._PR_FILE_LIMIT
            if at_provider_limit else False
        )
        return PullRequestEvidencePage(
            pull_request_number=number, kind="files", page=page,
            per_page=self._PR_PAGE_SIZE, next_page=next_page,
            provider_limit_reached=provider_limit_reached,
            items=items,
        )

    async def get_pull_request_file_patch(
        self, repository: ParsedRepositoryUrl, number: int, path: str, page: int = 1
    ) -> PullRequestFilePatch:
        normalized_path = self._normalize_file_path(path)
        for item in await self._pr_files(repository, number, page):
            if item["filename"] == normalized_path:
                patch = item.get("patch")
                status = "unavailable" if not isinstance(patch, str) else (
                    "too_large" if len(patch) > self._MAX_PATCH_CHARS else "available"
                )
                return PullRequestFilePatch(
                    path=normalized_path, page=page,
                    patch=patch if status == "available" else None,
                    patch_status=status, url=item["blob_url"],
                )
        raise AppError("File was not found on the requested pull request files page.", status_code=404)

    async def _pr_people_page(
        self, repository: ParsedRepositoryUrl, number: int, page: int,
        kind: str, endpoint: str,
    ) -> PullRequestEvidencePage:
        data = await self._get(endpoint, params=self._page_params(page))
        if kind == "reviews":
            items = [PullRequestReview(
                username=(item.get("user") or {}).get("login"), state=item["state"],
                submitted_at=item.get("submitted_at"), url=item["html_url"],
            ) for item in data]
        else:
            items = [PullRequestComment(
                username=(item.get("user") or {}).get("login"),
                body=(item.get("body") or "")[:self._MAX_COMMENT_CHARS],
                body_truncated=len(item.get("body") or "") > self._MAX_COMMENT_CHARS,
                created_at=item["created_at"],
                url=item["html_url"],
                path=item.get("path") if kind == "review_comments" else None,
            ) for item in data]
        return PullRequestEvidencePage(
            pull_request_number=number, kind=kind, page=page,
            per_page=self._PR_PAGE_SIZE,
            next_page=page + 1 if len(items) == self._PR_PAGE_SIZE else None,
            items=items,
        )

    async def list_pull_request_reviews(
        self, repository: ParsedRepositoryUrl, number: int, page: int = 1
    ) -> PullRequestEvidencePage:
        endpoint = f"{self._pr_endpoint(repository, number)}/reviews"
        return await self._pr_people_page(repository, number, page, "reviews", endpoint)

    async def list_pull_request_comments(
        self, repository: ParsedRepositoryUrl, number: int, page: int = 1,
        *, review_comments: bool = False,
    ) -> PullRequestEvidencePage:
        endpoint = (f"{self._pr_endpoint(repository, number)}/comments" if review_comments else
                    f"/repos/{repository.owner}/{repository.repository}/issues/{number}/comments")
        return await self._pr_people_page(
            repository, number, page,
            "review_comments" if review_comments else "conversation_comments", endpoint,
        )

    @staticmethod
    def _normalize_directory_path(path: str) -> str:
        normalized_path = path.strip().strip("/")
        if not normalized_path or normalized_path == ".":
            return ""
        parts = normalized_path.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise AppError("Directory path must be a repository-relative path.", status_code=422)
        return normalized_path

    @staticmethod
    def _normalize_file_path(path: str) -> str:
        normalized_path = GitHubClient._normalize_directory_path(path)
        if not normalized_path:
            raise AppError("File path must not be empty.", status_code=422)
        return normalized_path

    @staticmethod
    def _to_directory_entry(data: dict[str, object]) -> DirectoryEntry:
        entry_type = {"dir": "directory"}.get(str(data["type"]), str(data["type"]))
        if entry_type not in {"file", "directory", "symlink", "submodule"}:
            raise AppError("GitHub returned an unsupported repository entry type.")
        return DirectoryEntry(
            path=str(data["path"]),
            name=str(data["name"]),
            entry_type=entry_type,
            size_bytes=(
                data.get("size")
                if entry_type != "directory" and isinstance(data.get("size"), int)
                else None
            ),
        )

