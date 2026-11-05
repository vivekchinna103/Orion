"""End-to-end HTTP graph tests using local model and worker substitutes."""

import io
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from backend.agents.execution.repository_worker import RepositoryWorker
from backend.agents.execution.state import Evidence, ExecutionReport, TaskFindings, TaskResult
from backend.agents.execution.synthesis import SynthesisAgent
from backend.agents.planning_schema import PlanningDecision
from backend.agents.workflow import ExecutionWorkflow
from backend.errors import AppError
from backend.logging_config import logger
from backend.main import app
from backend.repository_urls import ParsedRepositoryUrl
from test_agent import QueuedChatModel, requested_tool
from test_planning import planner_model


def plan(*tasks):
    return {"outcome": "plan", "message": None, "tasks": [
        {"id": identifier, "agent": agent, "objective": objective,
         "reasoning_tier": tier, "depends_on": dependencies}
        for identifier, agent, objective, tier, dependencies in tasks
    ]}


def repo_task(identifier, objective, dependencies=None, tier="easy"):
    return identifier, "repository_analyst", objective, tier, dependencies or []


def finish(summary, reference="README.md"):
    return AIMessage(content="", tool_calls=[requested_tool("submit_findings", {
        "summary": summary,
        "evidence": [{"reference": reference, "description": "Relevant code"}],
        "uncertainties": ["Runtime behavior not verified"],
    }, "finish")])


def draft(heading, *points):
    return AIMessage(content=json.dumps({"sections": [{
        "heading": heading,
        "points": [{"text": text, "source_ids": sources} for text, sources in points],
    }]}))


class AnswerWorkflowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.repository = ParsedRepositoryUrl("owner", "repo")
        self.body = {"repository_url": self.repository.normalized_url,
                     "question": "Explain the entry point and test setup"}
        self.stream = io.StringIO()
        handler = logger.handlers[0]
        previous = handler.setStream(self.stream)
        self.addCleanup(handler.setStream, previous)

    async def post_ask(self, payload, *, worker=None, synthesis_model=None, implementation_worker=None):
        router = planner_model(payload)
        patches = [patch("backend.agents.planning_agent.create_model_for_role", return_value=router)]
        if worker is not None:
            patches.append(patch("backend.agents.execution.repository_worker.RepositoryWorker", return_value=worker))
        if synthesis_model is not None:
            patches.append(patch("backend.agents.workflow.SynthesisAgent",
                                 return_value=SynthesisAgent(model=synthesis_model)))
        if implementation_worker is not None:
            patches.append(patch("backend.agents.execution.implementation_worker.ImplementationWorker",
                                 return_value=implementation_worker))
        from contextlib import ExitStack
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                return await client.post("/api/v1/agent/ask", json=self.body)

    async def test_github_rate_limit_is_unavailable_not_answered(self):
        model = QueuedChatModel(replies=[AIMessage(content="", tool_calls=[
            requested_tool("get_repository_metadata", {}, "metadata"),
        ]), finish("Unable to inspect the repository")])
        worker = RepositoryWorker(model_factory=lambda _: model)
        payload = plan(repo_task("t1", "Identify the default branch"))
        with patch("backend.tools.repository.get_repository_metadata", new_callable=AsyncMock,
                   side_effect=AppError("GitHub API rate limit is exhausted.", status_code=429)):
            response = await self.post_ask(payload, worker=worker)
        data = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data["status"], "not_available")
        self.assertEqual(data["execution"]["results"][0]["error"], "rate_limited")
        self.assertIn("rate limited", data["answer"])
        self.assertEqual(len(model.invocations), 1)

    async def test_tool_budget_exhaustion_is_unavailable_not_failed(self):
        decision = PlanningDecision.model_validate(plan(repo_task("t1", "Explain test setup")))
        report = ExecutionReport(results=(TaskResult(
            task_id="t1", status="failed", error="tool_budget_exhausted",
        ),))
        outcome = await SynthesisAgent().compose("Explain test setup", decision, report)
        self.assertEqual(outcome.status, "not_available")
        self.assertIn("tool budget exhausted", outcome.answer)

    async def test_single_task_uses_tier_and_final_answer_model(self):
        model = QueuedChatModel(replies=[finish("The entry point is main.py", "main.py")])
        factory = Mock(return_value=model)
        payload = plan(repo_task("t1", "Explain entry point", tier="hard"))
        synthesis = QueuedChatModel(replies=[draft(
            "Repository", ("The entry point is main.py.", ["s1"]),
            ("Runtime behavior not verified.", []),
        )])
        response = await self.post_ask(payload, worker=RepositoryWorker(model_factory=factory),
                                       synthesis_model=synthesis)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "answered")
        self.assertEqual(data["execution"]["results"][0]["status"], "completed")
        self.assertIn("main.py", data["answer"])
        self.assertIn("Runtime behavior not verified", data["answer"])
        factory.assert_called_once_with("hard")
        self.assertEqual(len(synthesis.invocations), 1)
        self.assertNotIn("Title-only output:", synthesis.invocations[0][0].content)
        self.assertEqual(json.loads(model.invocations[0][1].content)["assigned_objective"], "Explain entry point")

    async def test_two_tasks_run_and_synthesis_receives_both_findings(self):
        workers = [QueuedChatModel(replies=[finish("Entry point finding", "main.py")]),
                   QueuedChatModel(replies=[finish("Testing finding", "tests/test_main.py")])]
        models = iter(workers)
        worker = RepositoryWorker(model_factory=lambda _: next(models))
        synthesis = QueuedChatModel(replies=[draft(
            "Repository", ("The entry point has test coverage in tests/test_main.py.", ["s1", "s2"]),
            ("Tests are described in tests/test_main.py.", ["s2"]),
        )])
        payload = plan(repo_task("t1", "Explain entry point"), repo_task("t2", "Explain testing"))
        response = await self.post_ask(payload, worker=worker, synthesis_model=synthesis)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "answered")
        self.assertEqual([item["status"] for item in data["execution"]["results"]], ["completed", "completed"])
        self.assertIn("test coverage", data["answer"])
        messages = synthesis.invocations[0]
        self.assertIsInstance(messages[0], SystemMessage)
        self.assertIsInstance(messages[1], HumanMessage)
        context = json.loads(messages[1].content)
        self.assertEqual([item["task_id"] for item in context["completed_tasks"]], ["t1", "t2"])
        self.assertEqual(context["completed_tasks"][0]["findings"]["evidence"][0]["reference"], "main.py")

    async def test_split_pr_participants_are_preserved_by_final_answer_agent(self):
        decision = PlanningDecision.model_validate(plan(
            ("t1", "code_changes_analyst", "Identify PR #212 participants", "easy", []),
            ("t2", "code_changes_analyst", "Summarize PR #212 code changes", "medium", []),
        ))
        report = ExecutionReport(results=(
            TaskResult(task_id="t1", status="completed", findings=TaskFindings(
                summary="PR #212 participants:\n- PR opener: @alice\n- Commit authors (1 commit inspected): @bob (1 commit)",
                evidence=(Evidence(reference="https://github.com/owner/repo/pull/212",
                                   description="PR opener"),),
            )),
            TaskResult(task_id="t2", status="completed", findings=TaskFindings(
                summary="The patch changes authentication.",
                evidence=(Evidence(reference="src/auth.ts", description="Changed code"),),
            )),
        ))
        model = QueuedChatModel(replies=[draft(
            "PR #212", ("PR opener: @alice", ["s1"]),
            ("Commit authors (1 commit inspected): @bob (1 commit)", ["s1"]),
            ("The patch changes authentication in src/auth.ts.", ["s2"]),
        )])
        result = await SynthesisAgent(model=model).compose(
            "Who worked on PR #212 and summarize its changes?", decision, report,
        )
        self.assertEqual(result.status, "answered")
        self.assertIn("PR opener: @alice", result.answer)
        self.assertIn("The patch changes authentication", result.answer)
        self.assertEqual(len(model.invocations), 1)
        self.assertTrue(result.answer.startswith("## PR #212\n\n1. "))

    async def test_combined_pr_task_uses_final_answer_agent(self):
        decision = PlanningDecision.model_validate(plan(
            ("t1", "code_changes_analyst", "Identify PR #212 participants and summarize changes", "medium", []),
        ))
        report = ExecutionReport(results=(TaskResult(task_id="t1", status="completed", findings=TaskFindings(
            summary=("PR #212 participants:\n- PR opener: @alice\n"
                     "- Commit authors (1 commit inspected): @bob (1 commit)\n\n"
                     "Code summary:\nThe patch changes authentication."),
            evidence=(Evidence(reference="src/auth.ts", description="Changed code"),),
        )),))
        model = QueuedChatModel(replies=[draft(
            "PR #212", ("PR opener: @alice", ["s1"]),
            ("Commit authors (1 commit inspected): @bob (1 commit)", ["s1"]),
            ("The patch changes authentication in src/auth.ts.", ["s1"]),
        )])
        result = await SynthesisAgent(model=model).compose(
            "Who worked on PR #212 and summarize its changes?", decision, report,
        )
        self.assertEqual(result.status, "answered")
        self.assertEqual(len(model.invocations), 1)
        self.assertIn("3. The patch changes authentication", result.answer)

    async def test_final_answer_cannot_change_verified_participants(self):
        decision = PlanningDecision.model_validate(plan(
            ("t1", "code_changes_analyst", "Identify participants", "easy", []),
            ("t2", "code_changes_analyst", "Summarize changes", "medium", []),
        ))
        report = ExecutionReport(results=(
            TaskResult(task_id="t1", status="completed", findings=TaskFindings(
                summary="PR #212 participants:\n- PR opener: @alice",
            )),
            TaskResult(task_id="t2", status="completed", findings=TaskFindings(
                summary="The patch changes authentication.",
            )),
        ))
        model = QueuedChatModel(replies=[draft(
            "PR #212", ("PR opener: @mallory", []),
            ("The patch changes authentication.", []),
        )])
        result = await SynthesisAgent(model=model).compose(
            "Who worked on PR #212 and summarize its changes?", decision, report,
        )
        self.assertEqual(result.status, "answered")
        self.assertIn("@alice", result.answer)
        self.assertNotIn("@mallory", result.answer)
        self.assertTrue(result.answer.startswith("## PR #212\n\n1. "))

    async def test_final_answer_preserves_plan_grounding_and_file_labels(self):
        decision = PlanningDecision.model_validate(plan(
            ("t1", "issue_investigator", "Explain issue #42", "medium", []),
            ("t2", "implementation_planner", "Plan a fix for issue #42", "medium", ["t1"]),
        ))
        report = ExecutionReport(results=(
            TaskResult(task_id="t1", status="completed", findings=TaskFindings(
                summary="Issue #42 reports incorrect averages.",
            )),
            TaskResult(task_id="t2", status="completed", findings=TaskFindings(
                summary=("Goal: Correct averaging.\n"
                         "Grounding: Current repository files were inspected.\n"
                         "Plan:\n1. Update the average handler. Why: It owns the result.\n"
                         "   Existing files: src/api.py\n"
                         "   Proposed new files: tests/test_average.py\n"
                         "Validation: Test empty input."),
            )),
        ))
        model = QueuedChatModel(replies=[AIMessage(content=json.dumps({"sections": [
            {"heading": "Plan", "points": [
                {"text": "Grounding: Current repository files were inspected.", "source_ids": []},
                {"text": "Update the average handler. Existing files: src/api.py; Proposed new files: tests/test_average.py.", "source_ids": []},
                {"text": "Test empty input.", "source_ids": []},
            ]},
            {"heading": "Issue #42", "points": [
                {"text": "Issue #42 reports incorrect averages.", "source_ids": []},
            ]},
        ]}))])
        result = await SynthesisAgent(model=model).compose("Plan a fix for issue #42", decision, report)
        self.assertEqual(result.status, "answered")
        self.assertIn("Proposed new files: tests/test_average.py", result.answer)

    async def test_topic_order_and_source_ids_are_backend_checked(self):
        decision = PlanningDecision.model_validate(plan(
            ("t1", "issue_investigator", "Explain issue #42", "medium", []),
            ("t2", "code_changes_analyst", "Summarize PR #43", "medium", []),
        ))
        report = ExecutionReport(results=(
            TaskResult(task_id="t1", status="completed", findings=TaskFindings(
                summary="Issue #42 is closed.",
                evidence=(Evidence(reference="https://github.com/owner/repo/issues/42",
                                   description="Issue status"),),
            )),
            TaskResult(task_id="t2", status="completed", findings=TaskFindings(
                summary="PR #43 changes validation.",
                evidence=(Evidence(reference="https://github.com/owner/repo/pull/43",
                                   description="PR changes"),),
            )),
        ))
        model = QueuedChatModel(replies=[AIMessage(content=json.dumps({"sections": [
            {"heading": "Issue #42", "points": [
                {"text": "Issue #42 is closed.", "source_ids": ["s1"]}]},
            {"heading": "PR #43", "points": [
                {"text": "PR #43 changes validation.", "source_ids": ["s2"]}]},
        ]}))])
        result = await SynthesisAgent(model=model).compose(
            "Explain issue #42 and summarize PR #43", decision, report,
        )
        self.assertEqual(result.status, "answered")
        self.assertLess(result.answer.index("## Issue #42"), result.answer.index("## PR #43"))
        self.assertIn("[Source](https://github.com/owner/repo/issues/42)", result.answer)
        self.assertIn("[Source](https://github.com/owner/repo/pull/43)", result.answer)

        invalid = QueuedChatModel(replies=[AIMessage(content=json.dumps({"sections": [
            {"heading": "PR #43", "points": [
                {"text": "Unverified claim.", "source_ids": ["s999"]}]},
            {"heading": "Issue #42", "points": [
                {"text": "Issue #42 is closed.", "source_ids": ["s1"]}]},
        ]}))])
        fallback = await SynthesisAgent(model=invalid).compose(
            "Explain issue #42 and summarize PR #43", decision, report,
        )
        self.assertEqual(fallback.status, "answered")
        self.assertNotIn("Unverified claim", fallback.answer)
        self.assertLess(fallback.answer.index("## Issue #42"), fallback.answer.index("## PR #43"))

    async def test_single_title_request_returns_one_linked_suggestion(self):
        decision = PlanningDecision.model_validate(plan(
            ("t1", "code_changes_analyst", "Suggest a title for PR #212", "medium", []),
        ))
        report = ExecutionReport(results=(TaskResult(
            task_id="t1", status="completed", findings=TaskFindings(
                summary="1. fix: support passwordless login",
                evidence=(Evidence(reference="https://github.com/owner/repo/pull/212",
                                   description="Inspected PR"),),
            ),
        ),))
        model = QueuedChatModel(replies=[draft(
            "PR #212", ("fix: support passwordless login", ["s1"]),
        )])
        result = await SynthesisAgent(model=model).compose(
            "Suggest one better title for PR #212", decision, report, self.repository,
        )
        self.assertEqual(result.status, "answered")
        self.assertEqual(result.answer.count("\n1. "), 1)
        self.assertNotIn("\n2. ", result.answer)
        self.assertIn("[Source](https://github.com/owner/repo/pull/212)", result.answer)
        self.assertIn("exactly 1", model.invocations[0][0].content)

    async def test_internal_objective_or_missing_citation_triggers_clean_fallback(self):
        decision = PlanningDecision.model_validate(plan(repo_task("t1", "Locate tests")))
        report = ExecutionReport(results=(TaskResult(
            task_id="t1", status="completed", findings=TaskFindings(
                summary="Tests live in tests/.",
                evidence=(Evidence(reference="tests", description="Test directory"),),
            ),
        ),))
        for text, sources in (("Locate tests: Tests live in tests/.", ["s1"]),
                              ("Tests live in tests/.", [])):
            with self.subTest(text=text, sources=sources):
                model = QueuedChatModel(replies=[draft("Repository", (text, sources))])
                result = await SynthesisAgent(model=model).compose(
                    "Where are the tests?", decision, report, self.repository,
                )
                self.assertNotIn("Locate tests:", result.answer)
                self.assertIn("[Source](https://github.com/owner/repo/tree/HEAD/tests)", result.answer)

    async def test_mixed_pr_and_repository_topics_keep_question_order(self):
        decision = PlanningDecision.model_validate(plan(
            ("t1", "code_changes_analyst", "Summarize PR #43", "medium", []),
            ("t2", "repository_analyst", "Explain test setup", "easy", []),
        ))
        report = ExecutionReport(results=(
            TaskResult(task_id="t1", status="completed",
                       findings=TaskFindings(summary="PR #43 changes validation.")),
            TaskResult(task_id="t2", status="completed",
                       findings=TaskFindings(summary="The test setup uses fixtures.")),
        ))
        model = QueuedChatModel(replies=[AIMessage(content=json.dumps({"sections": [
            {"heading": "PR #43", "points": [
                {"text": "PR #43 changes validation.", "source_ids": []}]},
            {"heading": "Repository", "points": [
                {"text": "The test setup uses fixtures.", "source_ids": []}]},
        ]}))])
        result = await SynthesisAgent(model=model).compose(
            "Summarize PR #43 and explain the test setup", decision, report,
        )
        self.assertEqual(result.status, "answered")
        self.assertLess(result.answer.index("## PR #43"), result.answer.index("## Repository"))

    async def test_dependent_task_gets_prerequisite_findings_through_http_graph(self):
        first = QueuedChatModel(replies=[finish("Initial source finding")])
        second = QueuedChatModel(replies=[finish("Assessment using source")])
        models = iter((first, second))
        worker = RepositoryWorker(model_factory=lambda _: next(models))
        synthesis = QueuedChatModel(replies=[draft(
            "Repository", ("The assessment uses the source finding.", ["s1"]),
        )])
        payload = plan(repo_task("t1", "Explain source"),
                       repo_task("t2", "Assess source", ["t1"], tier="hard"))
        response = await self.post_ask(payload, worker=worker, synthesis_model=synthesis)
        self.assertEqual(response.json()["status"], "answered")
        context = json.loads(second.invocations[0][1].content)
        self.assertEqual(context["prerequisite_evidence"][0]["findings"]["summary"], "Initial source finding")
        self.assertEqual(context["assigned_objective"], "Assess source")

    async def test_failed_specialist_does_not_hide_completed_repository_work(self):
        model = QueuedChatModel(replies=[finish("Repository tests exist")])
        worker = RepositoryWorker(model_factory=lambda _: model)
        payload = plan(repo_task("t1", "Explain tests"),
                       ("t2", "implementation_planner", "Plan a feature implementation", "medium", []),
                       repo_task("t3", "Assess impact", ["t1", "t2"]))
        response = await self.post_ask(payload, worker=worker,
                                       implementation_worker=AsyncMock(side_effect=RuntimeError("offline failure")))
        data = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data["status"], "partially_answered")
        self.assertEqual([item["status"] for item in data["execution"]["results"]],
                         ["completed", "failed", "blocked"])
        self.assertIn("Repository tests exist", data["answer"])
        self.assertIn("Plan a feature implementation", data["answer"])
        self.assertIn("Unanswered parts", data["answer"])
        self.assertNotIn("planned", data["status"])

    async def test_synthesis_failure_preserves_findings_without_false_partial_status(self):
        worker = RepositoryWorker(model_factory=lambda _: QueuedChatModel(replies=[finish("One finding")]))
        synthesis = QueuedChatModel(failure_message="provider-secret-sentinel")
        payload = plan(repo_task("t1", "First objective"), repo_task("t2", "Second objective"))
        response = await self.post_ask(payload, worker=worker, synthesis_model=synthesis)
        data = response.json()
        self.assertEqual(data["status"], "answered")
        self.assertTrue(data["answer"].startswith("## Repository\n\n1. "))
        self.assertNotIn("First objective:", data["answer"])
        self.assertIn("[Source](https://github.com/owner/repo/blob/HEAD/README.md)", data["answer"])
        self.assertNotIn("provider-secret-sentinel", response.text)
        self.assertNotIn("provider-secret-sentinel", self.stream.getvalue())

    async def test_clarification_does_not_invoke_execution(self):
        response = await self.post_ask({"outcome": "clarify", "tasks": [], "message": "Which PR?"})
        self.assertEqual(response.json()["status"], "clarification_required")
        self.assertIsNone(response.json()["execution"])
