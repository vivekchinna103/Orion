"""Adapt implementation planning to the existing execution findings contract."""

from collections.abc import Callable

from langchain_core.language_models import BaseChatModel

from ...logging_config import logger, traced
from ..implementation_agent import ImplementationPlanner
from ..implementation_schema import render_implementation_plan
from ..model import ReasoningTier, create_model_for_role
from .repository_worker import build_task_context
from .state import TaskFindings, TaskInput


class ImplementationWorker:
    def __init__(self, *, model_factory: Callable[[ReasoningTier], BaseChatModel] | None = None):
        self._model_factory = model_factory

    @traced("implementation_worker.run")
    async def __call__(self, request: TaskInput) -> TaskFindings:
        context = build_task_context(request, agent="implementation_planner")
        # A design task needs at least ordinary reasoning even if the router says easy.
        tier: ReasoningTier = "medium" if request.task.reasoning_tier == "easy" else request.task.reasoning_tier
        logger.info("implementation_worker.context_prepared", extra={"fields": {
            "task_id": request.task.id, "dependency_count": len(request.dependency_results),
            "context_chars": len(context), "reasoning_tier": tier,
        }})
        model = (self._model_factory(tier) if self._model_factory else
                 create_model_for_role("implementation_planner", reasoning_tier=tier))
        try:
            plan = await ImplementationPlanner(request.repository, model=model).investigate(context)
            return TaskFindings(
                summary=render_implementation_plan(plan), evidence=plan.evidence,
                uncertainties=plan.assumptions,
            )
        finally:
            if self._model_factory is None:
                await model.client.aio.aclose()
                model.client.close()
