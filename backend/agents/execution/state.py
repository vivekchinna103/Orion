"""Explicit inputs/results; only declared prerequisite findings cross workers."""

from typing import Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...repository_urls import ParsedRepositoryUrl
from ..planning_schema import PlannedTask, PlanningDecision, TaskId


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    reference: str = Field(min_length=1, max_length=1000)
    description: str = Field(min_length=1, max_length=1000)


class TaskFindings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    summary: str = Field(min_length=1, max_length=16000)
    evidence: tuple[Evidence, ...] = Field(default=(), max_length=30)
    uncertainties: tuple[str, ...] = Field(default=(), max_length=20)


class TaskResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    task_id: TaskId
    status: Literal["completed", "failed", "blocked"]
    findings: TaskFindings | None = None
    error: Literal["worker_unavailable", "worker_failed", "timeout", "dependency_failed", "rate_limited", "tool_budget_exhausted"] | None = None

    @model_validator(mode="after")
    def consistent_result(self):
        if self.status == "completed":
            if self.findings is None or self.error is not None:
                raise ValueError("Completed tasks need findings and no error.")
        elif self.findings is not None or self.error is None:
            raise ValueError("Unsuccessful tasks need a safe error and no findings.")
        if (self.status == "blocked") != (self.error == "dependency_failed"):
            raise ValueError("Only dependency failures are blocked.")
        return self


class TaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    question: str = Field(min_length=1, max_length=4000)
    repository: ParsedRepositoryUrl
    task: PlannedTask
    dependency_results: tuple[TaskResult, ...] = ()


class TaskRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    task: PlannedTask
    status: Literal["pending", "running", "completed", "failed", "blocked"] = "pending"
    result: TaskResult | None = None


class ExecutionState(TypedDict):
    question: str
    repository: ParsedRepositoryUrl
    plan: PlanningDecision
    records: dict[str, TaskRecord]


class ExecutionReport(BaseModel):
    """Ordered terminal task outcomes, not a synthesized user answer."""
    results: tuple[TaskResult, ...]
