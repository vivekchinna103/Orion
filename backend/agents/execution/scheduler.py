"""Rolling dispatch: wait for the next completion, not an entire parallel batch."""

import asyncio
from collections.abc import Mapping

from ...logging_config import logger
from ...chat_progress import ProgressEvent, ProgressSink
from .state import ExecutionState, TaskInput, TaskRecord, TaskResult
from .worker import Worker, execute_task


class ExecutionScheduler:
    """One instance per invocation; async handles never enter LangGraph state."""

    def __init__(
        self, workers: Mapping[str, Worker], concurrency: int, timeout: float,
        *, progress: ProgressSink | None = None,
    ):
        self.workers = dict(workers)
        self.concurrency = concurrency
        self.timeout = timeout
        self.running: dict[str, asyncio.Task] = {}
        self.progress = progress

    async def schedule(self, state: ExecutionState) -> dict:
        records = dict(state["records"])
        # Repeat so failure propagates even when dependents precede parents in the list.
        changed = True
        while changed:
            changed = False
            for identifier, record in records.items():
                if record.status != "pending":
                    continue
                dependencies = [records[key] for key in record.task.depends_on]
                if any(item.status in ("failed", "blocked") for item in dependencies):
                    result = TaskResult(task_id=identifier, status="blocked", error="dependency_failed")
                elif record.task.agent not in self.workers:
                    result = TaskResult(task_id=identifier, status="failed", error="worker_unavailable")
                else:
                    continue
                records[identifier] = TaskRecord(task=record.task, status=result.status, result=result)
                if self.progress:
                    await self.progress(ProgressEvent(
                        stage="agent", status=result.status, task_id=identifier,
                        agent_name=record.task.agent,
                    ))
                logger.warning("execution.task." + result.status, extra={"fields": {
                    "task_id": identifier, "error": result.error,
                }})
                changed = True

        for identifier, record in records.items():
            if len(self.running) >= self.concurrency:
                break
            if record.status != "pending":
                continue
            dependencies = [records[key] for key in record.task.depends_on]
            if not all(item.status == "completed" for item in dependencies):
                continue
            # Deep copies isolate workers from authoritative state and one another.
            request = TaskInput(
                question=state["question"], repository=state["repository"],
                task=record.task.model_copy(deep=True),
                dependency_results=tuple(item.result.model_copy(deep=True) for item in dependencies),
            )
            self.running[identifier] = asyncio.create_task(execute_task(
                self.workers[record.task.agent], request, self.timeout))
            records[identifier] = TaskRecord(task=record.task, status="running")
            if self.progress:
                await self.progress(ProgressEvent(
                    stage="agent", status="running", task_id=identifier,
                    agent_name=record.task.agent,
                ))
        if not self.running and any(item.status in ("pending", "running") for item in records.values()):
            raise RuntimeError("Execution stalled despite a validated task graph.")
        return {"records": records}

    async def collect(self, state: ExecutionState) -> dict:
        done, _ = await asyncio.wait(self.running.values(), return_when=asyncio.FIRST_COMPLETED)
        records = dict(state["records"])
        for identifier, handle in list(self.running.items()):
            if handle not in done:
                continue
            result = handle.result()
            records[identifier] = TaskRecord(task=records[identifier].task, status=result.status, result=result)
            if self.progress:
                await self.progress(ProgressEvent(
                    stage="agent", status=result.status, task_id=identifier,
                    agent_name=records[identifier].task.agent,
                ))
            del self.running[identifier]
        return {"records": records}

    async def close(self):
        # Caller cancellation must not leave detached API/tool calls running.
        for handle in self.running.values():
            handle.cancel()
        await asyncio.gather(*self.running.values(), return_exceptions=True)
        self.running.clear()
