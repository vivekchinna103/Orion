"""Bounded history search and truthful coverage, without live GitHub calls."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from backend.agents.execution.historical_search import introduction_term, search_added_text
from backend.agents.execution.code_changes_worker import CodeChangesWorker
from backend.agents.execution.state import TaskFindings, TaskInput
from backend.agents.planning_schema import PlannedTask
from backend.errors import AppError
from backend.github.client import GitHubClient
from backend.main import app
from backend.repository_urls import ParsedRepositoryUrl
from test_planning import planner_model


def commits(count: int) -> list[dict[str, str]]:
    return [{"sha": f"{index:040x}",
             "url": f"https://github.com/owner/repo/commit/{index:040x}"}
            for index in range(count, 0, -1)]


class HistoricalSearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.repository = ParsedRepositoryUrl(owner="owner", repository="repo")
        self.client = Mock()
        self.client.get_repository_metadata = AsyncMock(return_value=Mock(default_branch="main"))
        self.client.list_repository_commits = AsyncMock()
        self.client.get_commit_files_page = AsyncMock()

    def test_only_explicit_quoted_introduction_requests_match(self):
        self.assertEqual(introduction_term(
            "Find the commit that first introduced `deprecated` anywhere in this repository"
        ), "deprecated")
        self.assertEqual(introduction_term("Find the first commit that introduced deprecated"),
                         "deprecated")
        self.assertEqual(introduction_term("Find the commit that first introduced deprecated"),
                         "deprecated")
        self.assertIsNone(introduction_term("Summarize commit `abcdef1234`"))

    async def test_commit_api_normalizes_results_and_validates_sha(self):
        sha = f"{1:040x}"
        async with GitHubClient() as client:
            with patch.object(client, "_get", new_callable=AsyncMock,
                              return_value=[{"sha": sha, "html_url": f"https://github.com/owner/repo/commit/{sha}"}]) as get:
                listed = await client.list_repository_commits(self.repository, "main", limit=51)
            get.assert_awaited_once_with(
                "/repos/owner/repo/commits", params={"sha": "main", "per_page": 51, "page": 1},
            )
            self.assertEqual(listed[0]["sha"], sha)
            with patch.object(client, "_get", new_callable=AsyncMock, return_value={
                "html_url": f"https://github.com/owner/repo/commit/{sha}",
                "files": [{"filename": "src/a.py", "blob_url": "https://github.com/blob",
                           "patch": "+deprecated"}],
            }) as get:
                files, maybe_more = await client.get_commit_files_page(self.repository, sha)
            self.assertEqual(files[0]["patch"], "+deprecated")
            self.assertFalse(maybe_more)
            get.assert_awaited_once_with(
                f"/repos/owner/repo/commits/{sha}", params={"page": 1, "per_page": 100},
            )
            with self.assertRaises(AppError):
                await client.get_commit_files_page(self.repository, "not-a-sha")

    async def test_candidate_is_not_called_first_when_older_history_remains(self):
        self.client.list_repository_commits.return_value = commits(51)

        async def files(_repository, sha, page):
            self.assertEqual(page, 1)
            patch_text = "@@ -1 +1 @@\n-old\n+deprecated = True" if sha == f"{3:040x}" else \
                         "@@ -1 +1 @@\n-old\n+new"
            return [{"path": "src/config.py", "patch": patch_text,
                     "url": "https://github.com/owner/repo/blob/main/src/config.py"}], False

        self.client.get_commit_files_page.side_effect = files
        findings = await search_added_text(self.client, self.repository, "deprecated")
        self.assertIn(f"{3:040x}", findings.summary)
        self.assertIn("Checked 50 commit diffs", findings.summary)
        self.assertNotIn("first verified", findings.summary)
        self.assertTrue(any("does not establish the first" in item for item in findings.uncertainties))
        self.assertTrue(any("capped at the 50" in item for item in findings.uncertainties))
        self.assertEqual(self.client.get_commit_files_page.await_count, 50)
        self.client.list_repository_commits.assert_awaited_once_with(
            self.repository, "main", limit=51,
        )

    async def test_missing_patch_is_reported_as_incomplete(self):
        self.client.list_repository_commits.return_value = commits(2)
        self.client.get_commit_files_page.side_effect = [
            ([{"path": "image.png", "patch": None, "url": "https://github.com/x"}], False),
            ([{"path": "src/a.py", "patch": "@@ -0,0 +1 @@\n+hello", "url": "https://github.com/y"}], False),
        ]
        findings = await search_added_text(self.client, self.repository, "deprecated")
        self.assertIn("2 checked commit diffs", findings.summary)
        self.assertIn("1 completely inspected", findings.summary)
        self.assertTrue(any("missing, unreadable, or partial" in item
                            for item in findings.uncertainties))

    async def test_time_limit_reports_actual_count(self):
        self.client.list_repository_commits.return_value = commits(51)

        async def slow_files(*_args):
            await asyncio.sleep(0.1)
            return [], False

        self.client.get_commit_files_page.side_effect = slow_files
        with patch("backend.agents.execution.historical_search.MAX_SECONDS", 0.02):
            findings = await search_added_text(self.client, self.repository, "deprecated")
        self.assertIn("0 checked commit diffs", findings.summary)
        self.assertTrue(any("time limit" in item for item in findings.uncertainties))

    async def test_http_route_uses_bounded_search_without_model_diff_scanning(self):
        sha = f"{1:040x}"
        plan = {"outcome": "plan", "message": None, "tasks": [{
            "id": "t1", "agent": "code_changes_analyst",
            "objective": "Find the commit that first introduced `deprecated`",
            "reasoning_tier": "medium", "depends_on": [],
        }]}
        with (
            patch("backend.agents.planning_agent.create_model_for_role",
                  return_value=planner_model(plan)),
            patch("backend.agents.execution.code_changes_worker.CodeChangesWorker",
                  return_value=CodeChangesWorker(model_factory=Mock())),
            patch.object(GitHubClient, "get_repository_metadata", new_callable=AsyncMock,
                         return_value=Mock(default_branch="main")),
            patch.object(GitHubClient, "list_repository_commits", new_callable=AsyncMock,
                         return_value=commits(1)),
            patch.object(GitHubClient, "get_commit_files_page", new_callable=AsyncMock,
                         return_value=([{"path": "src/a.py", "patch": "+deprecated = True",
                                        "url": f"https://github.com/owner/repo/blob/{sha}/src/a.py"}], False)),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post("/api/v1/agent/ask", json={
                    "repository_url": self.repository.normalized_url,
                    "question": "Find the commit that first introduced `deprecated` anywhere",
                })
        self.assertEqual(response.status_code, 200)
        self.assertIn(sha, response.json()["answer"])
        self.assertIn("default-branch history", response.json()["answer"])

    async def test_history_objective_is_not_swallowed_by_another_pr_objective(self):
        request = TaskInput(
            question="Find the commit that first introduced `deprecated` and summarize PR #212",
            repository=self.repository,
            task=PlannedTask(
                id="t1", agent="code_changes_analyst", reasoning_tier="medium",
                objective="Find the commit that first introduced `deprecated`",
                depends_on=[],
            ),
        )
        expected = TaskFindings(summary="Bounded history findings")
        with patch("backend.agents.execution.code_changes_worker.search_added_text",
                   new_callable=AsyncMock, return_value=expected) as search:
            findings = await CodeChangesWorker(model_factory=Mock())(request)
        self.assertEqual(findings, expected)
        self.assertEqual(search.await_args.args[-1], "deprecated")


if __name__ == "__main__":
    unittest.main()
