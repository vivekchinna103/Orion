"""Offline status-first issue investigation regressions."""

import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from langchain_core.messages import AIMessage

from backend.agents.execution.issue_worker import IssueWorker, requested_issues
from backend.agents.execution.state import TaskInput
from backend.agents.planning_schema import PlannedTask
from backend.errors import AppError
from backend.github.client import GitHubClient
from backend.main import app
from backend.repository_urls import ParsedRepositoryUrl
from backend.tools.issues import bind_issue_tools
from test_agent import QueuedChatModel, requested_tool
from test_planning import planner_model


class IssueWorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.repository = ParsedRepositoryUrl("owner", "repo")
        self.issue = {
            "number": 42, "title": "Login fails", "state": "closed",
            "state_reason": "completed", "body": "Login error", "body_truncated": False,
            "author_username": "alice", "closed_by_username": "maintainer",
            "closed_at": "2026-10-01T00:00:00Z", "comments_count": 1,
            "url": "https://github.com/owner/repo/issues/42",
        }

    def task(self, question: str, objective: str) -> TaskInput:
        return TaskInput(question=question, repository=self.repository, task=PlannedTask(
            id="t1", agent="issue_investigator", objective=objective,
            reasoning_tier="medium", depends_on=[],
        ))

    def test_issue_identifiers_are_repository_scoped(self):
        self.assertEqual(requested_issues("Is issue #42 closed?", "owner", "repo"), frozenset({42}))
        self.assertEqual(requested_issues("Is #42 closed?", "owner", "repo"), frozenset({42}))
        self.assertEqual(requested_issues(
            "Explain https://github.com/owner/repo/issues/42", "owner", "repo"), frozenset({42}))
        self.assertEqual(requested_issues(
            "Explain https://github.com/elsewhere/repo/issues/42", "owner", "repo"), frozenset())

    async def test_status_only_uses_one_issue_read_and_no_model(self):
        factory = Mock()
        with (patch.object(GitHubClient, "get_issue", new_callable=AsyncMock, return_value=self.issue) as issue,
              patch.object(GitHubClient, "list_issue_comments", new_callable=AsyncMock) as comments,
              patch.object(GitHubClient, "list_issue_timeline", new_callable=AsyncMock) as timeline):
            findings = await IssueWorker(model_factory=factory)(
                self.task("Is issue #42 closed?", "Check issue #42 status"))
        issue.assert_awaited_once()
        comments.assert_not_awaited()
        timeline.assert_not_awaited()
        factory.assert_not_called()
        self.assertIn("Issue #42 is closed", findings.summary)
        self.assertNotIn("fixed", findings.summary)

    async def test_missing_issue_stops_before_comments_or_model(self):
        factory = Mock()
        with (patch.object(GitHubClient, "get_issue", new_callable=AsyncMock,
                           side_effect=AppError("missing", status_code=404)),
              patch.object(GitHubClient, "list_issue_comments", new_callable=AsyncMock) as comments):
            findings = await IssueWorker(model_factory=factory)(
                self.task("Why was issue #42 closed?", "Explain why issue #42 was closed"))
        self.assertIn("could not find issue #42", findings.summary)
        comments.assert_not_awaited()
        factory.assert_not_called()

    async def test_resolution_uses_comments_and_timeline_tools(self):
        model = QueuedChatModel(replies=[
            AIMessage(content="", tool_calls=[
                requested_tool("list_issue_comments", {"page": 1}, "comments"),
                requested_tool("list_issue_timeline", {"page": 1}, "timeline"),
            ]),
            AIMessage(content="", tool_calls=[requested_tool("submit_findings", {
                "summary": "Issue #42 is closed; maintainer confirmed a fix, but code was not verified.",
                "evidence": [{"reference": "https://github.com/owner/repo/issues/42#issuecomment-1",
                              "description": "Maintainer confirmation"}],
                "uncertainties": ["Linked code was not inspected."],
            }, "finish")]),
        ])
        with (patch.object(GitHubClient, "get_issue", new_callable=AsyncMock, return_value=self.issue),
              patch.object(GitHubClient, "list_issue_comments", new_callable=AsyncMock,
                           return_value={"page": 1, "next_page": None, "coverage_limited": False,
                                         "items": [{"username": "maintainer", "author_association": "MEMBER",
                                                    "body": "Fixed in 2.4", "url": "https://github.com/owner/repo/issues/42#issuecomment-1"}]}) as comments,
              patch.object(GitHubClient, "list_issue_timeline", new_callable=AsyncMock,
                           return_value={"page": 1, "next_page": None, "coverage_limited": False,
                                         "items": []}) as timeline):
            findings = await IssueWorker(model_factory=lambda _: model)(
                self.task("Was issue #42 resolved?", "Assess whether issue #42 was resolved"))
        comments.assert_awaited_once()
        timeline.assert_awaited_once()
        self.assertIn("maintainer confirmed", findings.summary)
        context = json.loads(model.invocations[0][1].content)
        self.assertEqual(context["issue"]["state"], "closed")

    async def test_issue_client_normalizes_and_rejects_pull_request(self):
        raw = {"number": 42, "title": "Login fails", "state": "closed",
               "state_reason": "completed", "body": "Login error", "user": {"login": "alice"},
               "closed_by": {"login": "maintainer"}, "closed_at": "2026-10-01T00:00:00Z",
               "comments": 1, "html_url": "https://github.com/owner/repo/issues/42"}
        async with GitHubClient() as client:
            with patch.object(client, "_get", new_callable=AsyncMock, return_value=raw):
                issue = await client.get_issue(self.repository, 42)
                self.assertEqual(issue["state"], "closed")
                self.assertEqual(issue["closed_by_username"], "maintainer")
            with patch.object(client, "_get", new_callable=AsyncMock,
                              return_value={**raw, "pull_request": {"url": "https://api.github.com/pulls/42"}}):
                with self.assertRaises(AppError):
                    await client.get_issue(self.repository, 42)

    async def test_http_graph_routes_status_question_to_issue_worker(self):
        payload = {"outcome": "plan", "message": None, "tasks": [{
            "id": "t1", "agent": "issue_investigator", "objective": "Check issue #42 status",
            "reasoning_tier": "easy", "depends_on": [],
        }]}
        with (patch("backend.agents.planning_agent.create_model_for_role",
                    return_value=planner_model(payload)),
              patch.object(GitHubClient, "get_issue", new_callable=AsyncMock,
                           return_value=self.issue) as get_issue):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://test") as client:
                response = await client.post("/api/v1/agent/ask", json={
                    "repository_url": self.repository.normalized_url,
                    "question": "Is issue #42 closed?",
                })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "answered")
        self.assertIn("Issue #42 is closed", response.json()["answer"])
        get_issue.assert_awaited_once()

    async def test_linked_pr_tool_rejects_cross_repository_reference(self):
        async with GitHubClient() as client:
            with (patch.object(client, "list_issue_timeline", new_callable=AsyncMock,
                               return_value={"items": [{"source_is_pull_request": True,
                                                        "source_number": 12,
                                                        "source_url": "https://github.com/other/repo/pull/12"}]}),
                  patch.object(client, "get_pull_request", new_callable=AsyncMock) as get_pr):
                tools = {tool.name: tool for tool in bind_issue_tools(self.repository, 42, client)}
                await tools["list_issue_timeline"].ainvoke({"page": 1})
                with self.assertRaises(AppError):
                    await tools["get_linked_pull_request"].ainvoke({"number": 12})
                get_pr.assert_not_awaited()
