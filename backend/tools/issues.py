"""Read-only, issue-scoped evidence tools for deeper investigations."""

from typing import Any

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, ConfigDict, Field

from ..errors import AppError
from ..github.client import GitHubClient
from ..repository_urls import ParsedRepositoryUrl


class IssuePageArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    page: int = Field(default=1, ge=1, le=1000, description="One-based issue evidence page.")


class LinkedPullRequestArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    number: int = Field(ge=1, description="PR number discovered in this issue's evidence.")


def bind_issue_tools(
    repository: ParsedRepositoryUrl, number: int, client: GitHubClient,
    *, linked_pull_requests: set[int] | None = None,
) -> list[BaseTool]:
    """Never give the model arbitrary repository or issue access."""
    allowed = linked_pull_requests if linked_pull_requests is not None else set()

    @tool("list_issue_comments", args_schema=IssuePageArguments)
    async def comments(page: int = 1) -> dict[str, Any]:
        """Read issue discussion, including author association, to find explicit explanations."""
        return await client.list_issue_comments(repository, number, page)

    @tool("list_issue_timeline", args_schema=IssuePageArguments)
    async def timeline(page: int = 1) -> dict[str, Any]:
        """Read issue events and linked PR references; references alone do not prove a fix."""
        result = await client.list_issue_timeline(repository, number, page)
        for item in result["items"]:
            if (item["source_is_pull_request"] and type(item["source_number"]) is int
                    and item["source_url"] ==
                    f"{repository.normalized_url}/pull/{item['source_number']}"):
                allowed.add(item["source_number"])
        return result

    @tool("get_linked_pull_request", args_schema=LinkedPullRequestArguments)
    async def pull_request(number: int) -> dict[str, Any]:
        """Read status and description of a PR already linked from this issue's timeline."""
        if number not in allowed:
            raise AppError("This PR was not found in the issue timeline.", status_code=422)
        return (await client.get_pull_request(repository, number)).model_dump(mode="json")

    return [comments, timeline, pull_request]
