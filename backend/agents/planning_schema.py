"""Untrusted model output becomes a bounded, structurally valid task graph."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_PLAN_TASKS = 6
TaskId = Annotated[str, Field(pattern=r"^t[1-6]$")]
Specialist = Literal[
    "repository_analyst", "code_changes_analyst", "issue_investigator",
    "implementation_planner",
]


class PlannedTask(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: TaskId
    agent: Specialist
    objective: str = Field(min_length=1, max_length=320)
    reasoning_tier: Literal["easy", "medium", "hard"]
    depends_on: list[TaskId] = Field(max_length=MAX_PLAN_TASKS - 1)


class PlanningDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    outcome: Literal["plan", "conversation", "clarify", "out_of_scope", "unavailable"]
    tasks: list[PlannedTask] = Field(max_length=MAX_PLAN_TASKS)
    message: str | None = Field(
        max_length=300,
        description="Null for a plan; otherwise a concise conversational reply, clarification, or scope explanation.",
    )

    @model_validator(mode="after")
    def validate_plan(self):
        if self.outcome != "plan":
            if self.tasks or not self.message:
                raise ValueError("Non-plan outcomes require a message and no tasks.")
            return self
        if not self.tasks or self.message is not None:
            raise ValueError("A plan requires tasks and a null message.")

        identifiers = {task.id for task in self.tasks}
        if len(identifiers) != len(self.tasks):
            raise ValueError("Task IDs must be unique.")
        for task in self.tasks:
            dependencies = set(task.depends_on)
            if len(dependencies) != len(task.depends_on):
                raise ValueError("Dependencies must be unique.")
            if task.id in dependencies or not dependencies <= identifiers:
                raise ValueError("Dependencies must name other tasks in this plan.")

        # Topological validation: list order is not execution order.
        completed: set[str] = set()
        while len(completed) < len(self.tasks):
            ready = {
                task.id for task in self.tasks
                if task.id not in completed and set(task.depends_on) <= completed
            }
            if not ready:
                raise ValueError("Task dependencies contain a cycle.")
            completed.update(ready)
        return self
