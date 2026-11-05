"""Injectable specialist boundary. No real agents/models are connected yet."""

import asyncio
from typing import Protocol

from ...errors import AppError, ToolBudgetExceeded
from ...logging_config import logger
from .state import TaskFindings, TaskInput, TaskResult


class Worker(Protocol):
    async def __call__(self, request: TaskInput) -> TaskFindings: ...


async def execute_task(worker: Worker, request: TaskInput, timeout: float) -> TaskResult:
    fields = {"task_id": request.task.id, "agent": request.task.agent}
    logger.info("execution.task.started", extra={"fields": fields})
    try:
        async with asyncio.timeout(timeout):
            output = await worker(request)
            # Revalidate even preconstructed model instances at this trust boundary.
            findings = TaskFindings.model_validate(
                output.model_dump() if isinstance(output, TaskFindings) else output)
    except TimeoutError:
        error = "timeout"
    except ToolBudgetExceeded:
        error = "tool_budget_exhausted"
    except AppError as failure:
        if failure.status_code == 429:
            error = "rate_limited"
        else:
            logger.error("execution.worker.failed", exc_info=True, extra={"fields": fields})
            error = "worker_failed"
    except Exception:
        # One worker boundary prevents a local failure from cancelling unrelated work.
        # Existing formatter omits exception messages and source text.
        logger.error("execution.worker.failed", exc_info=True, extra={"fields": fields})
        error = "worker_failed"
    else:
        logger.info("execution.task.completed", extra={"fields": fields})
        return TaskResult(task_id=fields["task_id"], status="completed", findings=findings)
    logger.warning("execution.task.failed", extra={"fields": {**fields, "error": error}})
    return TaskResult(task_id=fields["task_id"], status="failed", error=error)
