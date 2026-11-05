"""Execution correctness without model calls, GitHub, or timing-based ordering."""

import asyncio
import io
import unittest

from pydantic import ValidationError

from backend.agents.execution.state import Evidence, TaskFindings, TaskResult
from backend.agents.planning_schema import PlanningDecision
from backend.agents.workflow import ExecutionWorkflow
from backend.logging_config import configure_logging, logger
from backend.repository_urls import ParsedRepositoryUrl


def task(identifier, dependencies=(), agent="repository_analyst"):
    return dict(id=identifier, agent=agent, objective="Investigate " + identifier,
                reasoning_tier="hard", depends_on=list(dependencies))


def plan(*tasks):
    return PlanningDecision(outcome="plan", message=None, tasks=list(tasks))


class ExecutionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        configure_logging()
        self.repository = ParsedRepositoryUrl("owner", "repo")
        self.stream = io.StringIO()
        handler = logger.handlers[0]
        previous = handler.setStream(self.stream)
        self.addCleanup(handler.setStream, previous)

    async def run_workflow(self, tasks, worker, **settings):
        workflow = ExecutionWorkflow({"repository_analyst": worker}, **settings)
        return await asyncio.wait_for(workflow.run(tasks, "private-question", self.repository), 3)

    async def test_context_contains_only_direct_prerequisites_and_preserves_findings(self):
        received = {}

        async def worker(request):
            received[request.task.id] = request
            return TaskFindings(summary="private-summary-" + request.task.id,
                                evidence=(Evidence(reference="src/a.py:12", description="Relevant implementation"),),
                                uncertainties=("Runtime behavior not verified",))

        # t3 is unrelated. t4 receives t2, not a growing transcript of t1 and t3.
        report = await self.run_workflow(plan(task("t4", ["t2"]), task("t2", ["t1"]),
                                             task("t1"), task("t3")), worker)
        self.assertEqual([result.task_id for result in report.results], ["t4", "t2", "t1", "t3"])
        self.assertTrue(all(result.status == "completed" for result in report.results))
        self.assertEqual(received["t1"].dependency_results, ())
        self.assertEqual([result.task_id for result in received["t2"].dependency_results], ["t1"])
        self.assertEqual([result.task_id for result in received["t4"].dependency_results], ["t2"])
        context = received["t2"].dependency_results[0].findings
        self.assertEqual(context.summary, "private-summary-t1")
        self.assertEqual(context.evidence[0].reference, "src/a.py:12")
        self.assertEqual(context.uncertainties, ("Runtime behavior not verified",))
        self.assertEqual(received["t2"].question, "private-question")
        self.assertEqual(received["t2"].repository, self.repository)
        self.assertEqual(received["t2"].task.reasoning_tier, "hard")
        self.assertNotIn("private-question", self.stream.getvalue())
        self.assertNotIn("private-summary", self.stream.getvalue())

    async def test_parallel_roots_and_no_barrier_on_unrelated_slow_task(self):
        both_started = asyncio.Event()
        dependent_started = asyncio.Event()
        started = set()

        async def worker(request):
            identifier = request.task.id
            started.add(identifier)
            if {"t1", "t2"} <= started:
                both_started.set()
            if identifier == "t1":
                await both_started.wait()
            elif identifier == "t2":
                # A batch barrier would deadlock: t3 must start before t2 ends.
                await dependent_started.wait()
            else:
                self.assertEqual(identifier, "t3")
                dependent_started.set()
            return TaskFindings(summary=identifier)

        report = await self.run_workflow(plan(task("t1"), task("t2"), task("t3", ["t1"])), worker, concurrency=2)
        self.assertTrue(all(result.status == "completed" for result in report.results))

    async def test_join_waits_for_both_results(self):
        async def worker(request):
            if request.task.id == "t3":
                self.assertEqual({result.task_id for result in request.dependency_results}, {"t1", "t2"})
            return TaskFindings(summary=request.task.id)

        await self.run_workflow(plan(task("t1"), task("t2"), task("t3", ["t1", "t2"])), worker)

    async def test_concurrency_limit_and_at_most_once(self):
        active = 0
        peak = 0
        calls = []
        release = asyncio.Event()

        async def worker(request):
            nonlocal active, peak
            calls.append(request.task.id)
            active += 1
            peak = max(peak, active)
            if active == 2:
                release.set()
            await release.wait()
            active -= 1
            return TaskFindings(summary=request.task.id)

        await self.run_workflow(plan(*(task(f"t{i}") for i in range(1, 7))), worker, concurrency=2)
        self.assertEqual(peak, 2)
        self.assertEqual(len(calls), 6)
        self.assertEqual(len(set(calls)), 6)

    async def test_failure_blocks_descendants_not_independent_work(self):
        called = []

        async def worker(request):
            called.append(request.task.id)
            if request.task.id == "t1":
                raise RuntimeError("secret-error-payload")
            return TaskFindings(summary="done")

        report = await self.run_workflow(plan(task("t3", ["t2"]), task("t2", ["t1"]),
                                             task("t1"), task("t4")), worker)
        self.assertEqual([item.status for item in report.results], ["blocked", "blocked", "failed", "completed"])
        self.assertEqual(set(called), {"t1", "t4"})
        self.assertNotIn("secret-error-payload", report.model_dump_json())
        self.assertNotIn("secret-error-payload", self.stream.getvalue())

    async def test_missing_worker_and_invalid_output_are_safe_failures(self):
        async def worker(request):
            return {"summary": " "}

        report = await self.run_workflow(plan(task("t1"), task("t2", agent="issue_investigator")), worker)
        self.assertEqual([item.error for item in report.results], ["worker_failed", "worker_unavailable"])

    async def test_timeout_blocks_dependents(self):
        async def worker(request):
            await asyncio.Event().wait()

        report = await self.run_workflow(plan(task("t1"), task("t2", ["t1"])), worker, task_timeout=0.02)
        self.assertEqual([item.error for item in report.results], ["timeout", "dependency_failed"])

    async def test_cancellation_cleans_up_running_workers(self):
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def worker(request):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        workflow = ExecutionWorkflow({"repository_analyst": worker})
        run = asyncio.create_task(workflow.run(plan(task("t1")), "Question", self.repository))
        try:
            await asyncio.wait_for(started.wait(), 3)
        finally:
            run.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await run
        self.assertTrue(stopped.is_set())

    async def test_worker_mutation_does_not_change_authoritative_plan(self):
        original = plan(task("t1"), task("t2", ["t1"]))

        async def worker(request):
            request.task.id = "t6"
            request.task.depends_on.clear()
            return TaskFindings(summary="done")

        report = await self.run_workflow(original, worker)
        self.assertEqual([result.task_id for result in report.results], ["t1", "t2"])
        self.assertEqual(original.tasks[1].depends_on, ["t1"])

    async def test_concurrent_invocations_do_not_share_results(self):
        async def worker(request):
            return TaskFindings(summary=request.question)

        workflow = ExecutionWorkflow({"repository_analyst": worker})
        reports = await asyncio.gather(*(workflow.run(plan(task("t1")), question, self.repository)
                                         for question in ("First", "Second")))
        self.assertEqual([report.results[0].findings.summary for report in reports], ["First", "Second"])

    async def test_invalid_or_nonplan_input_does_not_execute(self):
        calls = []

        async def worker(request):
            calls.append(request)
            return TaskFindings(summary="done")

        invalid = plan(task("t1"))
        invalid.tasks[0].depends_on.append("t1")
        with self.assertRaises(ValidationError):
            await self.run_workflow(invalid, worker)
        with self.assertRaises(ValueError):
            await self.run_workflow(PlanningDecision(outcome="clarify", tasks=[], message="Which PR?"), worker)
        self.assertEqual(calls, [])

    def test_configuration_and_result_invariants(self):
        for concurrency in (0, 7, 1.5, True):
            with self.assertRaises(ValueError):
                ExecutionWorkflow({}, concurrency=concurrency)
        for timeout in (0, -1, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                ExecutionWorkflow({}, task_timeout=timeout)
        with self.assertRaises(ValidationError):
            TaskResult(task_id="t1", status="completed")
        with self.assertRaises(ValidationError):
            TaskResult(task_id="t1", status="blocked", error="worker_failed")
