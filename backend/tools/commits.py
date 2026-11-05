"""Read-only, repository-bound commit evidence for deterministic history searches."""

from typing import Any

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, ConfigDict, Field

from ..errors import AppError
from ..github.client import GitHubClient
from ..repository_urls import ParsedRepositoryUrl


async def list_recent_commits(
    client: GitHubClient, repository: ParsedRepositoryUrl, branch: str, limit: int
) -> list[dict[str, str]]:
    return await client.list_repository_commits(repository, branch, limit=limit)


async def get_changed_files_page(
    client: GitHubClient, repository: ParsedRepositoryUrl, sha: str, page: int = 1
) -> tuple[list[dict[str, Any]], bool]:
    return await client.get_commit_files_page(repository, sha, page)


class CommitArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha: str = Field(min_length=7, max_length=64, description="Explicit commit SHA from the question or a verified parent.")


class CommitPageArguments(CommitArguments):
    page: int = Field(default=1, ge=1, le=30)


class CommitFileArguments(CommitPageArguments):
    path: str = Field(min_length=1, description="Exact path from list_commit_files.")


class CommitSnapshotArguments(CommitArguments):
    path: str = Field(min_length=1, description="Repository-relative file path at this commit.")


def bind_commit_tools(
    repository: ParsedRepositoryUrl, *, allowed_shas: frozenset[str], client: GitHubClient,
    preloaded_details: dict[str, dict[str, Any]] | None = None,
) -> list[BaseTool]:
    """Permit only user-supplied SHAs and their verified immediate parents."""
    requested = {sha.lower() for sha in allowed_shas}
    permitted = set(requested)
    detail_cache = dict(preloaded_details or {})

    def check_sha(sha: str) -> None:
        client._validate_commit_sha(sha)
        if sha.lower() not in permitted:
            raise AppError("This commit was not identified in the question or verified as a parent.", status_code=422)

    @tool("get_commit", args_schema=CommitArguments)
    async def details(sha: str) -> dict[str, Any]:
        """Read commit author, message, parent SHAs and change statistics."""
        check_sha(sha)
        result = detail_cache.get(sha.lower())
        if result is None:
            result = await client.get_commit_details(repository, sha)
            detail_cache[sha.lower()] = result
        detail_cache[result["sha"].lower()] = result
        if sha.lower() in requested:
            permitted.add(result["sha"].lower())
            permitted.update(parent.lower() for parent in result["parents"])
        return result

    @tool("list_commit_files", args_schema=CommitPageArguments)
    async def files(sha: str, page: int = 1) -> dict[str, Any]:
        """Page through changed-file metadata; patches remain separate to save tokens."""
        check_sha(sha)
        items, maybe_more = await client.get_commit_files_page(repository, sha, page)
        return {
            "sha": sha, "page": page,
            "next_page": page + 1 if maybe_more and page < 30 else None,
            "provider_limit_reached": maybe_more and page == 30,
            "items": [{key: value for key, value in item.items() if key != "patch"} |
                      {"patch_available": item["patch"] is not None} for item in items],
        }

    @tool("get_commit_file_patch", args_schema=CommitFileArguments)
    async def patch(sha: str, path: str, page: int = 1) -> dict[str, Any]:
        """Read one changed-file patch; missing or large patches are explicit."""
        check_sha(sha)
        normalized = client._normalize_file_path(path)
        items, _ = await client.get_commit_files_page(repository, sha, page)
        for item in items:
            if item["path"] == normalized:
                content = item["patch"]
                status = "unavailable" if content is None else (
                    "too_large" if len(content) > client._MAX_PATCH_CHARS else "available"
                )
                return {"sha": sha, "path": normalized, "page": page,
                        "patch": content if status == "available" else None,
                        "patch_status": status, "url": item["url"]}
        raise AppError("File was not found on this commit files page.", status_code=404)

    @tool("get_file_at_commit", args_schema=CommitSnapshotArguments)
    async def snapshot(sha: str, path: str) -> dict[str, Any]:
        """Read a selected file as it existed at an allowed commit or parent SHA."""
        check_sha(sha)
        result = await client.get_file_content(repository, path, ref=sha)
        content = result.content
        return {"sha": sha, "path": result.path, "size_bytes": result.size_bytes,
                "content_status": result.content_status,
                "content": content[:20_000] if content is not None else None,
                "content_truncated": content is not None and len(content) > 20_000}

    return [details, files, patch, snapshot]
