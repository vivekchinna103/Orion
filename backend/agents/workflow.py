"""Visible planning, execution and answer graph for RepoPilot."""

import math
from collections.abc import Mapping
from typing import NotRequired, TypedDict

from langchain_core.language_models import BaseChatModel
from langgraph.graph import END, START, StateGraph

from ..logging_config import traced
from ..chat_progress import ProgressEvent, ProgressSink
from ..models import RoutedAgentAnswer
from ..repository_urls import ParsedRepositoryUrl
from .planning_agent import PlanningAgent
from .planning_schema import PlanningDecision
from .execution.synthesis import SynthesisAgent
from .execution.scheduler import ExecutionScheduler
from .execution.state import ExecutionReport, ExecutionState, TaskInput, TaskRecord
from .execution.worker import Worker


class ExecutionWorkflow:
    """Dependency scheduler invoked by the answer graph for planned tasks.

    START -> schedule -> collect -> schedule ... -> END
    schedule launches ready workers up to capacity. collect waits for any completion.
    """

    def __init__(self, workers: Mapping[str, Worker] | None = None, *, concurrency: int = 3, task_timeout: float = 180):
        if type(concurrency) is not int or not 1 <= concurrency <= 6:
            raise ValueError("Concurrency must be between one and six.")
        if not math.isfinite(task_timeout) or task_timeout <= 0:
            raise ValueError("Task timeout must be finite and positive.")
        if workers is None:
            from .execution.code_changes_worker import CodeChangesWorker
            from .execution.issue_worker import IssueWorker
            from .execution.implementation_worker import ImplementationWorker
            from .execution.repository_worker import RepositoryWorker
            workers = {
                "repository_analyst": RepositoryWorker(),
                "code_changes_analyst": CodeChangesWorker(),
                "issue_investigator": IssueWorker(),
                "implementation_planner": ImplementationWorker(),
            }
        self._workers = dict(workers)
        self._concurrency = concurrency
        self._timeout = task_timeout

    @traced("execution.run")
    async def run(
        self, plan: PlanningDecision, question: str, repository: ParsedRepositoryUrl,
        *, progress: ProgressSink | None = None,
    ) -> ExecutionReport:
        # Snapshot and revalidate before doing any work, even if caller mutated a model.
        plan = PlanningDecision.model_validate(plan.model_dump())
        if plan.outcome != "plan":
            raise ValueError("Only an executable plan can enter this workflow.")
        TaskInput(question=question, repository=repository, task=plan.tasks[0])
        scheduler = ExecutionScheduler(self._workers, self._concurrency, self._timeout, progress=progress)

        # Graph architecture is intentionally visible here, not hidden in workers.
        graph = StateGraph(ExecutionState)
        graph.add_node("schedule", scheduler.schedule)
        graph.add_node("collect", scheduler.collect)
        graph.add_edge(START, "schedule")
        graph.add_conditional_edges("schedule", lambda _: "collect" if scheduler.running else "done", {
            "collect": "collect", "done": END,
        })
        graph.add_edge("collect", "schedule")
        try:
            state = await graph.compile().ainvoke({
                "question": question, "repository": repository, "plan": plan,
                "records": {task.id: TaskRecord(task=task) for task in plan.tasks},
            }, config={"recursion_limit": 2 * len(plan.tasks) + 3})
            return ExecutionReport(results=tuple(state["records"][task.id].result for task in plan.tasks))
        finally:
            await scheduler.close()


class InvestigationState(TypedDict):
    question: str
    planning: NotRequired[PlanningDecision]
    execution: NotRequired[ExecutionReport]
    result: NotRequired[RoutedAgentAnswer]


class RepositoryWorkflow:
    """HTTP answer graph: plan -> execute -> synthesize, or respond directly."""

    def __init__(
        self, repository: ParsedRepositoryUrl, *,
        router_model: BaseChatModel | None = None,
        executor: ExecutionWorkflow | None = None,
        synthesizer: SynthesisAgent | None = None,
        progress: ProgressSink | None = None,
    ) -> None:
        self._repository = repository
        self._planner = PlanningAgent(model=router_model)
        self._executor = executor if executor is not None else ExecutionWorkflow()
        self._synthesizer = synthesizer if synthesizer is not None else SynthesisAgent()
        self._progress = progress

        graph = StateGraph(InvestigationState)
        graph.add_node("planner", self._plan)
        graph.add_node("execute", self._execute)
        graph.add_node("synthesize", self._synthesize)
        graph.add_node("respond", self._respond)
        graph.add_edge(START, "planner")
        graph.add_conditional_edges("planner", self._next_node, {
            "execute": "execute", "respond": "respond",
        })
        graph.add_edge("execute", "synthesize")
        graph.add_edge("synthesize", END)
        graph.add_edge("respond", END)
        self._graph = graph.compile()

    @traced("workflow.answer")
    async def answer(self, question: str) -> RoutedAgentAnswer:
        state = await self._graph.ainvoke({"question": question}, config={"recursion_limit": 5})
        return state["result"]

    async def _plan(self, state: InvestigationState) -> dict:
        if self._progress:
            await self._progress(ProgressEvent(stage="planning", status="running"))
        plan = await self._planner.plan(state["question"])
        if self._progress:
            await self._progress(ProgressEvent(stage="planning", status="completed"))
        return {"planning": plan}

    @staticmethod
    def _next_node(state: InvestigationState) -> str:
        return "execute" if state["planning"].outcome == "plan" else "respond"

    async def _execute(self, state: InvestigationState) -> dict:
        options = {"progress": self._progress} if self._progress else {}
        return {"execution": await self._executor.run(
            state["planning"], state["question"], self._repository, **options,
        )}

    async def _synthesize(self, state: InvestigationState) -> dict:
        if self._progress:
            await self._progress(ProgressEvent(stage="finalizing", status="running"))
        outcome = await self._synthesizer.compose(
            state["question"], state["planning"], state["execution"], self._repository,
        )
        if self._progress:
            await self._progress(ProgressEvent(stage="finalizing", status="completed"))
        return {"result": RoutedAgentAnswer(
            answer=outcome.answer, tool_calls=[], planning=state["planning"],
            execution=state["execution"], status=outcome.status,
        )}

    async def _respond(self, state: InvestigationState) -> dict:
        plan = state["planning"]
        if plan.outcome == "clarify":
            status, answer = "clarification_required", plan.message
        elif plan.outcome == "conversation":
            status, answer = "answered", plan.message
        elif plan.outcome == "out_of_scope":
            status = "out_of_scope"
            answer = plan.message
        elif plan.outcome == "unavailable":
            status = "not_available"
            answer = plan.message
        else:
            raise ValueError("A plan must enter the execution branch.")
        return {"result": RoutedAgentAnswer(
            answer=answer, tool_calls=[], planning=plan, status=status,
        )}
