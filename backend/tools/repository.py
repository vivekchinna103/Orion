"""Tools for retrieving GitHub repository-level information."""

from typing import Any

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, ConfigDict, Field

from ..github.client import GitHubClient
from ..logging_config import traced
from ..models import DirectoryContents, FileContent, RepositoryMetadata
from ..repository_urls import ParsedRepositoryUrl


@traced("tool.get_repository_metadata")
async def get_repository_metadata(repository: ParsedRepositoryUrl) -> RepositoryMetadata:
    """Fetch normalized metadata for a public GitHub repository."""
    async with GitHubClient() as client:
        return await client.get_repository_metadata(repository)


@traced("tool.get_directory_contents")
async def get_directory_contents(
    repository: ParsedRepositoryUrl, path: str = ""
) -> DirectoryContents:
    """Fetch normalized immediate children of a repository directory."""
    async with GitHubClient() as client:
        return await client.get_directory_contents(repository, path)


@traced("tool.get_file_content")
async def get_file_content(repository: ParsedRepositoryUrl, path: str) -> FileContent:
    """Retrieve UTF-8 text from a selected repository file when it is safe to read."""
    async with GitHubClient() as client:
        return await client.get_file_content(repository, path)


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DirectoryArguments(NoArguments):
    path: str = Field(default="", description="Repository-relative directory; empty for root.")


class FileArguments(NoArguments):
    path: str = Field(min_length=1, description="Repository-relative file path to read.")


def bind_repository_tools(repository: ParsedRepositoryUrl) -> list[BaseTool]:
    """Bind the repository in Python; the model can supply only validated paths."""

    @tool("get_repository_metadata", args_schema=NoArguments)
    async def metadata() -> dict[str, Any]:
        """Read metadata for the repository currently being analyzed."""
        return (await get_repository_metadata(repository)).model_dump(mode="json")

    @tool("get_directory_contents", args_schema=DirectoryArguments)
    async def directory(path: str = "") -> dict[str, Any]:
        """List immediate children of a directory. Use an empty path for root."""
        return (await get_directory_contents(repository, path)).model_dump(mode="json")

    @tool("get_file_content", args_schema=FileArguments)
    async def file(path: str) -> dict[str, Any]:
        """Read a text file identified by the user or directory inspection."""
        return (await get_file_content(repository, path)).model_dump(mode="json")

    return [metadata, directory, file]
