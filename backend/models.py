from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from .agents.planning_schema import PlanningDecision
from .agents.execution.state import ExecutionReport

class RepositoryInspectRequest(BaseModel):
    repository_url: str = Field(
        description="Public GitHub repository URL, for example https://github.com/owner/repository"
    )


class RepositoryMetadata(BaseModel):
    owner: str
    name: str
    full_name: str
    description: str | None
    default_branch: str
    visibility: str
    is_archived: bool
    repository_url: str
    api_url: str
    updated_at: datetime
    size_kb: int


class DirectoryContentsRequest(RepositoryInspectRequest):
    path: str = Field(
        default="",
        description="Repository-relative directory path. Leave empty for the repository root.",
    )


class DirectoryEntry(BaseModel):
    path: str
    name: str
    entry_type: Literal["file", "directory", "symlink", "submodule"]
    size_bytes: int | None


class DirectoryContents(BaseModel):
    path: str
    entries: list[DirectoryEntry]
    is_truncated: bool


class FileContentRequest(RepositoryInspectRequest):
    path: str = Field(description="Repository-relative path of the file to read.")


class FileContent(BaseModel):
    path: str
    size_bytes: int | None
    content: str | None
    content_status: Literal["available", "binary", "too_large", "not_a_file"]


class AgentQuestionRequest(RepositoryInspectRequest):
    question: str = Field(min_length=1, max_length=4_000)


class ToolCallTrace(BaseModel):
    name: str
    arguments: dict[str, Any]


class AgentAnswer(BaseModel):
    answer: str
    tool_calls: list[ToolCallTrace]


class RoutedAgentAnswer(AgentAnswer):
    planning: PlanningDecision
    status: Literal[
        "answered", "partially_answered", "failed", "clarification_required",
        "not_available", "out_of_scope",
    ]
    execution: ExecutionReport | None = None

