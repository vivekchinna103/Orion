"""Adapt executor tasks into scoped repository investigations and model context."""

import json
from collections.abc import Callable

from langchain_core.language_models import BaseChatModel

from ...errors import AppError
from ...logging_config import logger, traced
from ..model import ReasoningTier, create_model_for_role
from ..repository_agent import RepositoryAnalyst
from .state import TaskFindings, TaskInput

MAX_TASK_CONTEXT_CHARS = 120_000


def build_task_context(request: TaskInput, *, agent: str = "repository_analyst") -> str:
    """Reject malformed/oversized context; never silently omit prerequisite evidence."""
    if request.task.agent != agent:
        raise ValueError("Task context does not match this specialist.")
    actual = [item.task_id for item in request.dependency_results]
    if len(actual) != len(set(actual)) or set(actual) != set(request.task.depends_on):
        raise ValueError("Task context must match the declared prerequisites exactly.")
    if any(item.status != "completed" for item in request.dependency_results):
        raise ValueError("Only successful prerequisite results can be used as context.")
    context = json.dumps({
        "original_question": request.question,
        "assigned_objective": request.task.objective,
        "prerequisite_evidence": [item.model_dump(mode="json") for item in request.dependency_results],
    }, ensure_ascii=False)
    if len(context) > MAX_TASK_CONTEXT_CHARS:
        raise AppError("The task context exceeds the configured size limit.")
    return context


class RepositoryWorker:
    def __init__(self, *, model_factory: Callable[[ReasoningTier], BaseChatModel] | None = None):
        self._model_factory = model_factory

    @traced("repository_worker.run")
    async def __call__(self, request: TaskInput) -> TaskFindings:
        context = build_task_context(request)
        logger.info("repository_worker.context_prepared", extra={"fields": {
            "task_id": request.task.id, "dependency_count": len(request.dependency_results),
            "context_chars": len(context), "reasoning_tier": request.task.reasoning_tier,
        }})
        # One fresh analyst/model per task: no shared tool loop or conversation state.
        model = (self._model_factory(request.task.reasoning_tier) if self._model_factory else
                 create_model_for_role("repository_analyst", reasoning_tier=request.task.reasoning_tier))
        try:
            analyst = RepositoryAnalyst(request.repository, model=model)
            return await analyst.investigate(context)
        finally:
            # Injected models belong to their caller; only close clients we create.
            if self._model_factory is None:
                await model.client.aio.aclose()
                model.client.close()
