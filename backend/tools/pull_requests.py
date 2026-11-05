"""Read-only PR evidence tools, bound to one validated repository."""

from typing import Any

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, ConfigDict, Field

from ..errors import AppError
from ..github.client import GitHubClient
from ..github.pr_models import PullRequestDetails, PullRequestEvidencePage, PullRequestFilePatch
from ..logging_config import traced
from ..repository_urls import ParsedRepositoryUrl


@traced("tool.get_pull_request")
async def get_pull_request(repository: ParsedRepositoryUrl, number: int) -> PullRequestDetails:
    async with GitHubClient() as client:
        return await client.get_pull_request(repository, number)


@traced("tool.list_pull_request_commits")
async def list_pull_request_commits(
    repository: ParsedRepositoryUrl, number: int, page: int = 1
) -> PullRequestEvidencePage:
    async with GitHubClient() as client:
        return await client.list_pull_request_commits(repository, number, page)


@traced("tool.list_pull_request_files")
async def list_pull_request_files(
    repository: ParsedRepositoryUrl, number: int, page: int = 1
) -> PullRequestEvidencePage:
    async with GitHubClient() as client:
        return await client.list_pull_request_files(repository, number, page)


@traced("tool.get_pull_request_file_patch")
async def get_pull_request_file_patch(
    repository: ParsedRepositoryUrl, number: int, path: str, page: int = 1
) -> PullRequestFilePatch:
    async with GitHubClient() as client:
        return await client.get_pull_request_file_patch(repository, number, path, page)


@traced("tool.list_pull_request_reviews")
async def list_pull_request_reviews(
    repository: ParsedRepositoryUrl, number: int, page: int = 1
) -> PullRequestEvidencePage:
    async with GitHubClient() as client:
        return await client.list_pull_request_reviews(repository, number, page)


@traced("tool.list_pull_request_comments")
async def list_pull_request_comments(
    repository: ParsedRepositoryUrl, number: int, page: int = 1,
    *, review_comments: bool = False,
) -> PullRequestEvidencePage:
    async with GitHubClient() as client:
        return await client.list_pull_request_comments(
            repository, number, page, review_comments=review_comments,
        )


class PullRequestArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    number: int = Field(ge=1, description="Pull request number in the bound repository.")


class PullRequestPageArguments(PullRequestArguments):
    page: int = Field(default=1, ge=1, description="One-based page; use next_page to continue.")


class PullRequestFileArguments(PullRequestPageArguments):
    path: str = Field(min_length=1, description="Exact path from list_pull_request_files.")


def bind_pull_request_tools(
    repository: ParsedRepositoryUrl, *, allowed_numbers: frozenset[int] | None = None,
    client: GitHubClient | None = None,
    preloaded_details: dict[int, PullRequestDetails] | None = None,
) -> list[BaseTool]:
    """Bind a repository and reuse details fetched during reference validation."""

    def check_number(number: int) -> None:
        if allowed_numbers is not None and number not in allowed_numbers:
            raise AppError("This pull request was not identified in the user question.", status_code=422)

    @tool("get_pull_request", args_schema=PullRequestArguments)
    async def details(number: int) -> dict[str, Any]:
        """Get PR status, author, base/head SHAs, counts and description."""
        check_number(number)
        result = (preloaded_details or {}).get(number)
        if result is None:
            result = await (client.get_pull_request(repository, number) if client else
                            get_pull_request(repository, number))
        return result.model_dump(mode="json")

    @tool("list_pull_request_commits", args_schema=PullRequestPageArguments)
    async def commits(number: int, page: int = 1) -> dict[str, Any]:
        """Page through PR commits and linked GitHub author usernames; messages are clues, not proof of changes."""
        check_number(number)
        result = await (client.list_pull_request_commits(repository, number, page) if client else
                        list_pull_request_commits(repository, number, page))
        return result.model_dump(mode="json")

    @tool("list_pull_request_files", args_schema=PullRequestPageArguments)
    async def files(number: int, page: int = 1) -> dict[str, Any]:
        """Page through changed-file metadata, without loading patches into the model context."""
        check_number(number)
        result = await (client.list_pull_request_files(repository, number, page) if client else
                        list_pull_request_files(repository, number, page))
        return result.model_dump(mode="json")

    @tool("get_pull_request_file_patch", args_schema=PullRequestFileArguments)
    async def patch(number: int, path: str, page: int = 1) -> dict[str, Any]:
        """Read the patch for one file on its files page; unavailable or oversized patches are flagged."""
        check_number(number)
        result = await (client.get_pull_request_file_patch(repository, number, path, page) if client else
                        get_pull_request_file_patch(repository, number, path, page))
        return result.model_dump(mode="json")

    @tool("list_pull_request_reviews", args_schema=PullRequestPageArguments)
    async def reviews(number: int, page: int = 1) -> dict[str, Any]:
        """Page through reviewer usernames and review states."""
        check_number(number)
        result = await (client.list_pull_request_reviews(repository, number, page) if client else
                        list_pull_request_reviews(repository, number, page))
        return result.model_dump(mode="json")

    @tool("list_pull_request_conversation_comments", args_schema=PullRequestPageArguments)
    async def conversation(number: int, page: int = 1) -> dict[str, Any]:
        """Page through PR conversation participants and their comments."""
        check_number(number)
        result = await (client.list_pull_request_comments(repository, number, page) if client else
                        list_pull_request_comments(repository, number, page))
        return result.model_dump(mode="json")

    @tool("list_pull_request_review_comments", args_schema=PullRequestPageArguments)
    async def review_comments(number: int, page: int = 1) -> dict[str, Any]:
        """Page through inline review comments and commenter usernames."""
        check_number(number)
        result = await (client.list_pull_request_comments(
            repository, number, page, review_comments=True,
        ) if client else list_pull_request_comments(
            repository, number, page, review_comments=True,
        ))
        return result.model_dump(mode="json")

    return [details, commits, files, patch, reviews, conversation, review_comments]
