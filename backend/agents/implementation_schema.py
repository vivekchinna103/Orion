"""Typed, high-level planning contract before user-facing rendering."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .execution.state import Evidence


class ImplementationStep(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    action: str = Field(min_length=10, max_length=600)
    reason: str = Field(min_length=5, max_length=400)
    existing_files: tuple[str, ...] = Field(default=(), max_length=4)
    proposed_files: tuple[str, ...] = Field(default=(), max_length=4)


class ImplementationPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    goal: str = Field(min_length=10, max_length=500)
    grounding: Literal["repository_grounded", "high_level_only"]
    steps: tuple[ImplementationStep, ...] = Field(min_length=1, max_length=6)
    validation: tuple[str, ...] = Field(min_length=1, max_length=6)
    assumptions: tuple[str, ...] = Field(default=(), max_length=5)
    risks: tuple[str, ...] = Field(default=(), max_length=5)
    evidence: tuple[Evidence, ...] = Field(default=(), max_length=12)


def render_implementation_plan(plan: ImplementationPlan) -> str:
    """Keep the API's existing findings contract while retaining structured model output."""
    lines = [f"Goal: {plan.goal}"]
    if plan.grounding == "high_level_only":
        lines.append("Grounding: High-level plan; current repository files were not verified.")
    else:
        lines.append("Grounding: Current repository files were inspected.")
    lines.append("Plan:")
    for index, step in enumerate(plan.steps, 1):
        lines.append(f"{index}. {step.action} Why: {step.reason}")
        if step.existing_files:
            lines.append("   Existing files: " + ", ".join(step.existing_files))
        if step.proposed_files:
            lines.append("   Proposed new files: " + ", ".join(step.proposed_files))
    lines.append("Validation: " + "; ".join(plan.validation))
    if plan.risks:
        lines.append("Risks: " + "; ".join(plan.risks))
    return "\n".join(lines)
