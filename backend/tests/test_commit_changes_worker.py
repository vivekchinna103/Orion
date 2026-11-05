"""Offline SHA-targeted commit investigation tests."""

import unittest
from unittest.mock import AsyncMock, Mock, patch

from langchain_core.messages import AIMessage, ToolMessage

from backend.agents.execution.code_changes_worker import CodeChangesWorker, requested_commits
from backend.agents.execution.state import TaskFindings, TaskInput
from backend.agents.planning_schema import PlannedTask
from backend.errors import AppError
from backend.github.client import GitHubClient
from backend.models import FileContent
from backend.repository_urls import ParsedRepositoryUrl
from backend.tools.commits import bind_commit_tools
from test_agent import QueuedChatModel, requested_tool


class CommitChangesWorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.repository = ParsedRepositoryUrl(owner="owner", repository="repo")
        self.sha = "a" * 40
        self.parent = "b" * 40
        self.short = "a" * 7
        self.details = {
            "sha": self.sha,
            "url": f"https://github.com/owner/repo/commit/{self.sha}",
            "message": "Update authentication", "message_truncated": False,
            "author_username": "alice", "author_name": "Alice",
            "committer_username": "alice", "authored_at": "2026-10-01T10:00:00Z",
            "parents": [self.parent], "stats": {"additions": 1, "deletions": 1},
        }
        self.file = {
            "path": "src/auth.py", "status": "modified", "previous_path": None,
            "additions": 1, "deletions": 1,
            "patch": "@@ -1 +1 @@\n-old_check()\n+new_check()",
            "url": f"https://github.com/owner/repo/blob/{self.sha}/src/auth.py",
        }

    def task(self, question: str) -> TaskInput:
        return TaskInput(
            question=question, repository=self.repository,
            task=PlannedTask(id="t1", agent="code_changes_analyst",
                             objective=f"Explain commit {self.short}",
                             reasoning_tier="medium", depends_on=[]),
        )

    def test_only_question_supplied_commit_shas_are_selected(self):
        self.assertEqual(requested_commits(f"Explain commit {self.short}", "owner", "repo"),
                         frozenset({self.short}))
        self.assertEqual(requested_commits(
            f"Explain https://github.com/owner/repo/commit/{self.sha}", "owner", "repo"
        ), frozenset({self.sha}))
        self.assertEqual(requested_commits(
            f"Explain https://github.com/other/repo/commit/{self.sha}", "owner", "repo"
        ), frozenset())

    async def test_verified_short_sha_and_full_sha_share_one_detail_read(self):
        async with GitHubClient() as client:
            with patch.object(client, "get_commit_details", new_callable=AsyncMock,
                              return_value=self.details) as get:
                tool = {item.name: item for item in bind_commit_tools(
                    self.repository, allowed_shas=frozenset({self.short}), client=client,
                    preloaded_details={self.short: self.details},
                )}["get_commit"]
                await tool.ainvoke({"sha": self.short})
                await tool.ainvoke({"sha": self.sha})
            get.assert_not_awaited()

    async def test_commit_and_parent_are_read_but_unrequested_sha_is_rejected(self):
        model = QueuedChatModel(replies=[
            AIMessage(content="", tool_calls=[requested_tool("submit_findings", {
                "summary": "Changed authentication", "evidence": [], "uncertainties": [],
            }, "early")]),
            AIMessage(content="", tool_calls=[requested_tool(
                "get_commit", {"sha": "c" * 40}, "invalid",
            )]),
            AIMessage(content="", tool_calls=[requested_tool(
                "get_commit", {"sha": self.short}, "details",
            )]),
            AIMessage(content="", tool_calls=[requested_tool(
                "list_commit_files", {"sha": self.sha}, "files",
            )]),
            AIMessage(content="", tool_calls=[requested_tool("submit_findings", {
                "summary": "Changed authentication", "evidence": [], "uncertainties": [],
            }, "premature")]),
            AIMessage(content="", tool_calls=[
                requested_tool("get_commit_file_patch", {
                    "sha": self.sha, "path": "src/auth.py",
                }, "patch"),
                requested_tool("get_file_at_commit", {
                    "sha": self.parent, "path": "src/auth.py",
                }, "parent"),
            ]),
            AIMessage(content="", tool_calls=[requested_tool("submit_findings", {
                "summary": "Commit changed the authentication check.",
                "evidence": [{"reference": self.details["url"],
                              "description": "src/auth.py patch and parent file"}],
                "uncertainties": [],
            }, "finish")]),
        ])
        with (
            patch.object(GitHubClient, "get_commit_details", new_callable=AsyncMock,
                         return_value=self.details) as details,
            patch.object(GitHubClient, "get_commit_files_page", new_callable=AsyncMock,
                         return_value=([self.file], False)) as files,
            patch.object(GitHubClient, "get_file_content", new_callable=AsyncMock,
                         return_value=FileContent(path="src/auth.py", size_bytes=11,
                                                  content="old_check()", content_status="available")) as snapshot,
        ):
            findings = await CodeChangesWorker(model_factory=lambda _: model)(
                self.task(f"Explain commit {self.short} and compare its parent")
            )
        self.assertIn("authentication check", findings.summary)
        details.assert_awaited_once_with(self.repository, self.short)
        self.assertEqual(files.await_count, 2)
        snapshot.assert_awaited_once_with(self.repository, "src/auth.py", ref=self.parent)
        self.assertTrue(any(isinstance(message, ToolMessage) and "not identified" in message.content
                            for message in model.invocations[2]))
        self.assertTrue(any(isinstance(message, ToolMessage) and "relevant file patch" in message.content
                            for message in model.invocations[5]))

    async def test_sha_objective_is_not_swallowed_by_bounded_search_objective(self):
        expected = TaskFindings(summary="Commit findings")
        with (
            patch("backend.agents.execution.code_changes_worker.search_added_text",
                  new_callable=AsyncMock) as search,
            patch.object(GitHubClient, "get_commit_details", new_callable=AsyncMock,
                         return_value=self.details),
            patch("backend.agents.execution.code_changes_worker.CommitChangesAnalyst.investigate",
                  new_callable=AsyncMock, return_value=expected) as investigate,
        ):
            findings = await CodeChangesWorker(model_factory=lambda _: Mock())(
                self.task(f"Find the commit that first introduced `deprecated` and explain commit {self.short}")
            )
        self.assertEqual(findings, expected)
        search.assert_not_awaited()
        investigate.assert_awaited_once()

    async def test_missing_sha_stops_before_specialist_model_or_file_reads(self):
        factory = Mock()
        with (
            patch.object(GitHubClient, "get_commit_details", new_callable=AsyncMock,
                         side_effect=AppError("not found", status_code=404)) as details,
            patch.object(GitHubClient, "get_commit_files_page", new_callable=AsyncMock) as files,
        ):
            findings = await CodeChangesWorker(model_factory=factory)(
                self.task(f"Explain commit {self.short}")
            )
        self.assertEqual(findings.summary,
                         f"GitHub could not find commit {self.short} in the selected repository. "
                         "Please provide the correct commit SHA.")
        self.assertFalse(findings.evidence)
        self.assertFalse(findings.uncertainties)
        factory.assert_not_called()
        details.assert_awaited_once_with(self.repository, self.short)
        files.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
