"""Offline behavior and grounding tests for descriptive implementation plans."""

import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from langchain_core.messages import AIMessage, ToolMessage

from backend.agents.execution.implementation_worker import ImplementationWorker
from backend.agents.execution.state import Evidence, TaskFindings, TaskInput, TaskResult
from backend.agents.planning_schema import PlannedTask
from backend.main import app
from backend.models import DirectoryContents, FileContent
from backend.repository_urls import ParsedRepositoryUrl
from test_agent import QueuedChatModel, requested_tool
from test_planning import planner_model


def plan_output(*, existing="src/api.py", grounding="repository_grounded") -> dict:
    return {
        "goal": "Add an average calculation to the API without changing unrelated behavior.",
        "grounding": grounding,
        "steps": [{
            "action": "Add a reusable average calculation and call it from the relevant API handler.",
            "reason": "Keep calculation logic separate from request handling.",
            "existing_files": [existing] if existing else [],
            "proposed_files": [],
        }],
        "validation": ["Test normal, empty and invalid inputs through the API."],
        "assumptions": ["The relevant source file was unavailable."] if grounding == "high_level_only" else [],
        "risks": ["Define the desired behavior for empty input."],
        "evidence": ([{"reference": existing, "description": "Current API handler"}]
                     if existing else []),
    }


class ImplementationPlannerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.repository = ParsedRepositoryUrl("owner", "repo")

    def request(self, *, tier="medium", dependencies=()):
        return TaskInput(
            question="Plan an average API in this repository.", repository=self.repository,
            task=PlannedTask(id="t2" if dependencies else "t1", agent="implementation_planner",
                             objective="Plan an average API", reasoning_tier=tier,
                             depends_on=[item.task_id for item in dependencies]),
            dependency_results=dependencies,
        )

    @staticmethod
    def file_reply():
        return AIMessage(content="", tool_calls=[
            requested_tool("get_file_content", {"path": "src/api.py"}, "read-file"),
        ])

    @staticmethod
    def finish(payload, identifier="finish"):
        return AIMessage(content="", tool_calls=[requested_tool("submit_findings", payload, identifier)])

    async def test_grounded_plan_reads_current_file_and_stays_high_level(self):
        model = QueuedChatModel(replies=[self.file_reply(), self.finish(plan_output())])
        source = FileContent(path="src/api.py", size_bytes=14, content="def route(): ...", content_status="available")
        with patch("backend.tools.repository.get_file_content", new_callable=AsyncMock,
                   return_value=source) as read_file:
            findings = await ImplementationWorker(model_factory=lambda tier: model)(self.request(tier="easy"))
        read_file.assert_awaited_once()
        self.assertIn("1. Add a reusable average calculation", findings.summary)
        self.assertIn("Existing files: src/api.py", findings.summary)
        self.assertIn("Validation:", findings.summary)
        self.assertNotIn("def average", findings.summary)
        self.assertEqual(findings.evidence[0].reference, "src/api.py")
        tool_names = {tool.name if hasattr(tool, "name") else tool["function"]["name"]
                      for tool in model.bound_tools}
        self.assertEqual(tool_names, {"get_repository_metadata", "get_directory_contents",
                                      "get_file_content", "submit_findings"})

    async def test_unverified_existing_file_is_rejected_then_corrected(self):
        bad = plan_output(existing="src/imaginary.go")
        good = plan_output()
        model = QueuedChatModel(replies=[
            self.file_reply(), self.finish(bad, "bad-plan"), self.finish(good, "good-plan"),
        ])
        source = FileContent(path="src/api.py", size_bytes=14, content="def route(): ...", content_status="available")
        with patch("backend.tools.repository.get_file_content", new_callable=AsyncMock, return_value=source):
            findings = await ImplementationWorker(model_factory=lambda tier: model)(self.request())
        self.assertNotIn("imaginary.go", findings.summary)
        self.assertTrue(any(isinstance(message, ToolMessage) and message.status == "error"
                            for message in model.invocations[2]))

    async def test_grounded_plan_must_cite_current_source_not_only_prior_issue(self):
        bad = {**plan_output(existing=""),
               "evidence": [{"reference": "https://github.com/owner/repo/issues/42",
                             "description": "Issue report"}]}
        good = plan_output()
        model = QueuedChatModel(replies=[
            self.file_reply(), self.finish(bad, "bad-citation"), self.finish(good, "good-citation"),
        ])
        source = FileContent(path="src/api.py", size_bytes=14, content="def route(): ...", content_status="available")
        with patch("backend.tools.repository.get_file_content", new_callable=AsyncMock, return_value=source):
            findings = await ImplementationWorker(model_factory=lambda tier: model)(self.request())
        self.assertEqual(findings.evidence[0].reference, "src/api.py")
        self.assertTrue(any(isinstance(message, ToolMessage) and message.status == "error"
                            for message in model.invocations[2]))

    async def test_high_level_fallback_when_no_file_is_read(self):
        model = QueuedChatModel(replies=[
            AIMessage(content="", tool_calls=[requested_tool("get_directory_contents", {"path": ""}, "root")]),
            self.finish(plan_output(existing="", grounding="high_level_only")),
        ])
        with patch("backend.tools.repository.get_directory_contents", new_callable=AsyncMock,
                   return_value=DirectoryContents(path="", entries=[], is_truncated=False)):
            findings = await ImplementationWorker(model_factory=lambda tier: model)(self.request())
        self.assertIn("High-level plan; current repository files were not verified", findings.summary)
        self.assertNotIn("Existing files:", findings.summary)
        self.assertIn("relevant source file was unavailable", findings.uncertainties[0])

    async def test_prior_issue_findings_are_available_but_do_not_verify_current_files(self):
        prior = TaskResult(task_id="t1", status="completed", findings=TaskFindings(
            summary="Issue #42 reports incorrect averages.",
            evidence=(Evidence(reference="https://github.com/owner/repo/issues/42",
                               description="Issue report"),),
        ))
        model = QueuedChatModel(replies=[
            AIMessage(content="", tool_calls=[requested_tool("get_directory_contents", {"path": ""}, "root")]),
            self.finish({**plan_output(existing="", grounding="high_level_only"),
                         "evidence": [{"reference": "https://github.com/owner/repo/issues/42",
                                       "description": "Problem context"}]}),
        ])
        with patch("backend.tools.repository.get_directory_contents", new_callable=AsyncMock,
                   return_value=DirectoryContents(path="", entries=[], is_truncated=False)):
            findings = await ImplementationWorker(model_factory=lambda tier: model)(
                self.request(dependencies=(prior,)))
        context = json.loads(model.invocations[0][1].content)
        self.assertEqual(context["prerequisite_evidence"][0]["task_id"], "t1")
        self.assertIn("High-level plan", findings.summary)

    async def test_http_graph_routes_implementation_plan(self):
        model = QueuedChatModel(replies=[self.file_reply(), self.finish(plan_output())])
        payload = {"outcome": "plan", "message": None, "tasks": [{
            "id": "t1", "agent": "implementation_planner", "objective": "Plan an average API",
            "reasoning_tier": "medium", "depends_on": [],
        }]}
        source = FileContent(path="src/api.py", size_bytes=14, content="def route(): ...", content_status="available")
        with (patch("backend.agents.planning_agent.create_model_for_role",
                    return_value=planner_model(payload)),
              patch("backend.agents.execution.implementation_worker.ImplementationWorker",
                    return_value=ImplementationWorker(model_factory=lambda tier: model)),
              patch("backend.tools.repository.get_file_content", new_callable=AsyncMock,
                    return_value=source)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://test") as client:
                response = await client.post("/api/v1/agent/ask", json={
                    "repository_url": self.repository.normalized_url,
                    "question": "Plan an average API in this repository.",
                })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "answered")
        self.assertIn("Plan:", response.json()["answer"])
