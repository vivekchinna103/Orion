"""Offline PR worker and HTTP execution tests."""

import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from langchain_core.messages import AIMessage, ToolMessage

from backend.agents.execution.code_changes_worker import (
    CodeChangesWorker, requested_pull_requests,
)
from backend.agents.title_intent import is_pr_title_only_request, is_pr_title_request, requested_title_count
from backend.agents.execution.state import TaskInput
from backend.agents.planning_schema import PlannedTask
from backend.errors import AppError
from backend.github.client import GitHubClient
from backend.github.pr_models import (
    PullRequestDetails, PullRequestEvidencePage, PullRequestFile, PullRequestFilePatch,
    PullRequestCommit, PullRequestReview, PullRequestComment,
)
from backend.main import app
from backend.repository_urls import ParsedRepositoryUrl
from test_agent import QueuedChatModel, requested_tool
from test_planning import planner_model


def finish(summary: str):
    return AIMessage(content="", tool_calls=[requested_tool("submit_findings", {
        "summary": summary,
        "evidence": [{"reference": "https://github.com/owner/repo/pull/212",
                      "description": "PR details and changed files"}],
        "uncertainties": [],
    }, "finish")])


class CodeChangesWorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.repository = ParsedRepositoryUrl(owner="owner", repository="repo")
        self.details = PullRequestDetails(
            number=212, title="fix", body="Replace password authentication",
            state="open", draft=False, merged=False, merged_at=None,
            author_username="alice", base_ref="main", base_sha="base-sha",
            head_ref="login", head_sha="head-sha", commit_count=2,
            changed_file_count=1, additions=12, deletions=4,
            url="https://github.com/owner/repo/pull/212",
        )
        self.files = PullRequestEvidencePage(
            pull_request_number=212, kind="files", page=1, per_page=100,
            next_page=None, items=[PullRequestFile(
                path="src/auth.ts", previous_path=None, status="modified",
                additions=12, deletions=4, changes=16, blob_sha="blob-sha",
                url="https://github.com/owner/repo/blob/head/src/auth.ts",
                patch_available=True,
            )],
        )
        self.file_patch = PullRequestFilePatch(
            path="src/auth.ts", page=1, patch="@@ -1 +1 @@\n-password\n+passkey",
            patch_status="available", url="https://github.com/owner/repo/blob/head/src/auth.ts",
        )

    def task(self, question: str, objective: str) -> TaskInput:
        return TaskInput(
            question=question, repository=self.repository,
            task=PlannedTask(id="t1", agent="code_changes_analyst",
                             objective=objective, reasoning_tier="medium", depends_on=[]),
        )

    def test_only_explicit_pr_references_in_bound_repository_are_allowed(self):
        self.assertEqual(requested_pull_requests("Summarize PR #212", "owner", "repo"), frozenset({212}))
        self.assertEqual(requested_pull_requests(
            "Review https://github.com/owner/repo/pull/212", "owner", "repo"
        ), frozenset({212}))
        self.assertEqual(requested_pull_requests(
            "Review https://github.com/other/repo/pull/212", "owner", "repo"
        ), frozenset())
        self.assertEqual(requested_pull_requests("Explain this commit", "owner", "repo"), frozenset())
        self.assertTrue(is_pr_title_request("Suggest a better name for PR #212"))
        self.assertFalse(is_pr_title_request("Explain renamed variables in PR #212"))
        self.assertFalse(is_pr_title_request("What is the current title of PR #212?"))
        self.assertTrue(is_pr_title_only_request("Suggest a better title for PR #212"))
        self.assertTrue(is_pr_title_only_request("Suggest better titles for PR #212"))
        self.assertTrue(is_pr_title_only_request("Give me title suggestions for PR #212"))
        self.assertTrue(is_pr_title_only_request("Recommend alternative titles for PR #212"))
        self.assertFalse(is_pr_title_only_request("Suggest a title for PR #212 and summarize the changes"))
        self.assertFalse(is_pr_title_only_request("Suggest titles for PR #212 and provide a summary"))
        self.assertFalse(is_pr_title_only_request("Summarize PR #212 and suggest better titles"))
        self.assertEqual(requested_title_count("Suggest one better title for PR #212"), 1)
        self.assertEqual(requested_title_count("Suggest a better title for PR #212"), 1)
        self.assertEqual(requested_title_count("Suggest two titles for PR #212"), 2)
        self.assertEqual(requested_title_count("Suggest better titles for PR #212"), 3)
        self.assertFalse(is_pr_title_request("Explain the title of PR #212"))

    async def test_no_pr_reference_makes_no_model_or_github_call(self):
        factory = Mock()
        worker = CodeChangesWorker(model_factory=factory)
        with patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock) as get:
            findings = await worker(self.task("Explain this commit", "Explain commit history"))
        factory.assert_not_called()
        get.assert_not_awaited()
        self.assertIn("not fetched", findings.summary)

    async def test_participants_are_assembled_without_specialist_model(self):
        first_page = PullRequestEvidencePage(
            pull_request_number=212, kind="commits", page=1, per_page=100,
            next_page=2, items=[PullRequestCommit(
                sha="a" * 40, url="https://github.com/owner/repo/commit/" + "a" * 40,
                author_username="alice", author_name="Alice", committer_username="codex",
                authored_at="2026-10-01T10:00:00Z", message="change", message_truncated=False,
            )],
        )
        last_page = PullRequestEvidencePage(
            pull_request_number=212, kind="commits", page=2, per_page=100,
            next_page=None, items=[PullRequestCommit(
                sha="b" * 40, url="https://github.com/owner/repo/commit/" + "b" * 40,
                author_username="bob", author_name="Bob", committer_username="alice",
                authored_at="2026-10-02T10:00:00Z", message="test", message_truncated=False,
            )],
        )
        reviews_page = PullRequestEvidencePage(
            pull_request_number=212, kind="reviews", page=1, per_page=100,
            next_page=None, items=[PullRequestReview(
                username="reviewer", state="APPROVED",
                submitted_at="2026-10-03T10:00:00Z",
                url="https://github.com/owner/repo/pull/212#pullrequestreview-1",
            )],
        )
        comments_page = PullRequestEvidencePage(
            pull_request_number=212, kind="conversation_comments", page=1, per_page=100,
            next_page=None, items=[PullRequestComment(
                username="bob", body="Looks good", body_truncated=False,
                created_at="2026-10-03T10:00:00Z",
                url="https://github.com/owner/repo/pull/212#issuecomment-1", path=None,
            )],
        )
        review_comments_page = PullRequestEvidencePage(
            pull_request_number=212, kind="review_comments", page=1, per_page=100,
            next_page=None, items=[PullRequestComment(
                username="bob", body="Also here", body_truncated=False,
                created_at="2026-10-03T10:00:00Z",
                url="https://github.com/owner/repo/pull/212#discussion_r1", path="src/auth.ts",
            )],
        )
        factory = Mock()
        worker = CodeChangesWorker(model_factory=factory)

        async def comments(_, __, ___, page, *, review_comments=False):
            return review_comments_page if review_comments else comments_page

        with (
            patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock,
                         return_value=self.details),
            patch.object(GitHubClient, "list_pull_request_commits", new_callable=AsyncMock,
                         side_effect=[first_page, last_page]) as commits,
            patch.object(GitHubClient, "list_pull_request_reviews", new_callable=AsyncMock,
                         return_value=reviews_page),
            patch.object(GitHubClient, "list_pull_request_comments", new=comments),
        ):
            findings = await worker(self.task(
                "Who worked on PR #212? Separate the PR author, commit authors, reviewers, and commenters",
                "Identify participants of PR #212",
            ))
        factory.assert_not_called()
        self.assertIn("PR opener: @alice", findings.summary)
        self.assertIn("Commit authors (2 commits inspected): @alice (1 commit), @bob (1 commit)", findings.summary)
        self.assertIn("Committers: @alice (1 commit), @codex (1 commit)", findings.summary)
        self.assertIn("Reviewers: @reviewer (1 review)", findings.summary)
        self.assertIn("Commenters: @bob (2 comments)", findings.summary)
        self.assertEqual(len(findings.evidence), 2)
        self.assertEqual(findings.uncertainties, ())
        self.assertEqual(commits.await_count, 2)

    async def test_participants_can_report_incomplete_commit_coverage(self):
        first_page = PullRequestEvidencePage(
            pull_request_number=212, kind="commits", page=1, per_page=100,
            next_page=2, items=[PullRequestCommit(
                sha="a" * 40, url="https://github.com/owner/repo/commit/" + "a" * 40,
                author_username="alice", author_name="Alice", committer_username="codex",
                authored_at="2026-10-01T10:00:00Z", message="change", message_truncated=False,
            )],
        )
        empty_reviews = PullRequestEvidencePage(
            pull_request_number=212, kind="reviews", page=1, per_page=100,
            next_page=None, items=[],
        )
        empty_comments = PullRequestEvidencePage(
            pull_request_number=212, kind="conversation_comments", page=1, per_page=100,
            next_page=None, items=[],
        )
        worker = CodeChangesWorker(model_factory=Mock())
        with (
            patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock,
                         return_value=self.details),
            patch.object(GitHubClient, "list_pull_request_commits", new_callable=AsyncMock,
                         side_effect=[first_page, AppError("rate limit", status_code=429)]),
            patch.object(GitHubClient, "list_pull_request_reviews", new_callable=AsyncMock,
                         return_value=empty_reviews),
            patch.object(GitHubClient, "list_pull_request_comments", new_callable=AsyncMock,
                         return_value=empty_comments),
        ):
            findings = await worker(self.task(
                "Who contributed to PR #212?", "Identify participants of PR #212",
            ))
        self.assertIn("Commit authors (1 commit inspected): @alice (1 commit) (partial)", findings.summary)
        self.assertIn("Reviewers: None found", findings.summary)
        self.assertTrue(any("commits could not be fully checked" in note for note in findings.uncertainties))

    async def test_http_participant_answer_names_people_without_duplicate_pr_links(self):
        commit = PullRequestCommit(
            sha="a" * 40, url="https://github.com/owner/repo/commit/" + "a" * 40,
            author_username="bob", author_name="Bob", committer_username="codex",
            authored_at="2026-10-01T10:00:00Z", message="change", message_truncated=False,
        )
        commits = PullRequestEvidencePage(
            pull_request_number=212, kind="commits", page=1, per_page=100,
            next_page=None, items=[commit, commit],
        )
        empty_reviews = PullRequestEvidencePage(
            pull_request_number=212, kind="reviews", page=1, per_page=100,
            next_page=None, items=[],
        )
        empty_comments = PullRequestEvidencePage(
            pull_request_number=212, kind="conversation_comments", page=1,
            per_page=100, next_page=None, items=[],
        )
        factory = Mock()
        worker = CodeChangesWorker(model_factory=factory)
        plan = {"outcome": "plan", "message": None, "tasks": [{
            "id": "t1", "agent": "code_changes_analyst",
            "objective": "Identify PR #212 participants by role",
            "reasoning_tier": "easy", "depends_on": [],
        }]}
        with (
            patch("backend.agents.planning_agent.create_model_for_role",
                  return_value=planner_model(plan)),
            patch("backend.agents.execution.code_changes_worker.CodeChangesWorker",
                  return_value=worker),
            patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock,
                         return_value=self.details),
            patch.object(GitHubClient, "list_pull_request_commits", new_callable=AsyncMock,
                         return_value=commits),
            patch.object(GitHubClient, "list_pull_request_reviews", new_callable=AsyncMock,
                         return_value=empty_reviews),
            patch.object(GitHubClient, "list_pull_request_comments", new_callable=AsyncMock,
                         return_value=empty_comments),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test",
            ) as client:
                response = await client.post("/api/v1/agent/ask", json={
                    "repository_url": self.repository.normalized_url,
                    "question": "Who worked on PR #212? Separate the PR author, commit authors, reviewers, and commenter",
                })
        self.assertEqual(response.status_code, 200)
        answer = response.json()["answer"]
        self.assertIn("PR opener: @alice", answer)
        self.assertIn("Commit authors (2 commits inspected): @bob (2 commits)", answer)
        self.assertIn("Committers: @codex (2 commits)", answer)
        self.assertIn("Reviewers: None found", answer)
        self.assertEqual(answer.count("https://github.com/owner/repo/pull/212"), 2)
        factory.assert_not_called()

    async def test_participant_subtask_stays_deterministic_in_mixed_question(self):
        commit = PullRequestCommit(
            sha="a" * 40, url="https://github.com/owner/repo/commit/" + "a" * 40,
            author_username="bob", author_name="Bob", committer_username="codex",
            authored_at="2026-10-01T10:00:00Z", message="change", message_truncated=False,
        )
        commits = PullRequestEvidencePage(
            pull_request_number=212, kind="commits", page=1, per_page=100,
            next_page=None, items=[commit, commit],
        )
        empty_reviews = PullRequestEvidencePage(
            pull_request_number=212, kind="reviews", page=1, per_page=100,
            next_page=None, items=[],
        )
        empty_comments = PullRequestEvidencePage(
            pull_request_number=212, kind="conversation_comments", page=1,
            per_page=100, next_page=None, items=[],
        )
        factory = Mock()
        worker = CodeChangesWorker(model_factory=factory)
        with (
            patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock,
                         return_value=self.details),
            patch.object(GitHubClient, "list_pull_request_commits", new_callable=AsyncMock,
                         return_value=commits),
            patch.object(GitHubClient, "list_pull_request_reviews", new_callable=AsyncMock,
                         return_value=empty_reviews),
            patch.object(GitHubClient, "list_pull_request_comments", new_callable=AsyncMock,
                         return_value=empty_comments),
        ):
            findings = await worker(self.task(
                "Who worked on PR #212, and summarize the code changes?",
                "Identify participants of PR #212",
            ))
        self.assertIn("Commit authors (2 commits inspected): @bob", findings.summary)
        factory.assert_not_called()

    async def test_authors_only_skips_review_and_comment_calls(self):
        commit = PullRequestCommit(
            sha="a" * 40, url="https://github.com/owner/repo/commit/" + "a" * 40,
            author_username="bob", author_name="Bob", committer_username="codex",
            authored_at="2026-10-01T10:00:00Z", message="change", message_truncated=False,
        )
        commits = PullRequestEvidencePage(
            pull_request_number=212, kind="commits", page=1, per_page=100,
            next_page=None, items=[commit, commit],
        )
        factory = Mock()
        worker = CodeChangesWorker(model_factory=factory)
        with (
            patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock,
                         return_value=self.details),
            patch.object(GitHubClient, "list_pull_request_commits", new_callable=AsyncMock,
                         return_value=commits),
            patch.object(GitHubClient, "list_pull_request_reviews", new_callable=AsyncMock) as reviews,
            patch.object(GitHubClient, "list_pull_request_comments", new_callable=AsyncMock) as comments,
        ):
            findings = await worker(self.task(
                "List PR authors and commit authors for PR #212",
                "Identify PR #212 participants",
            ))
        self.assertIn("PR opener: @alice", findings.summary)
        self.assertIn("Commit authors (2 commits inspected): @bob", findings.summary)
        self.assertNotIn("Reviewers:", findings.summary)
        self.assertNotIn("Commenters:", findings.summary)
        reviews.assert_not_awaited()
        comments.assert_not_awaited()
        factory.assert_not_called()

    async def test_combined_participants_and_code_summary_use_both_paths(self):
        commit = PullRequestCommit(
            sha="a" * 40, url="https://github.com/owner/repo/commit/" + "a" * 40,
            author_username="bob", author_name="Bob", committer_username="codex",
            authored_at="2026-10-01T10:00:00Z", message="change", message_truncated=False,
        )
        commits = PullRequestEvidencePage(
            pull_request_number=212, kind="commits", page=1, per_page=100,
            next_page=None, items=[commit, commit],
        )
        empty_reviews = PullRequestEvidencePage(
            pull_request_number=212, kind="reviews", page=1, per_page=100,
            next_page=None, items=[],
        )
        empty_comments = PullRequestEvidencePage(
            pull_request_number=212, kind="conversation_comments", page=1,
            per_page=100, next_page=None, items=[],
        )
        model = QueuedChatModel(replies=[
            AIMessage(content="", tool_calls=[
                requested_tool("get_pull_request", {"number": 212}, "details"),
                requested_tool("list_pull_request_files", {"number": 212}, "files"),
            ]),
            AIMessage(content="", tool_calls=[requested_tool(
                "get_pull_request_file_patch",
                {"number": 212, "path": "src/auth.ts", "page": 1}, "patch",
            )]),
            finish("The diff replaces password authentication with passkeys."),
        ])
        worker = CodeChangesWorker(model_factory=lambda _: model)
        with (
            patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock,
                         return_value=self.details),
            patch.object(GitHubClient, "list_pull_request_commits", new_callable=AsyncMock,
                         return_value=commits),
            patch.object(GitHubClient, "list_pull_request_reviews", new_callable=AsyncMock,
                         return_value=empty_reviews),
            patch.object(GitHubClient, "list_pull_request_comments", new_callable=AsyncMock,
                         return_value=empty_comments),
            patch.object(GitHubClient, "list_pull_request_files", new_callable=AsyncMock,
                         return_value=self.files),
            patch.object(GitHubClient, "get_pull_request_file_patch", new_callable=AsyncMock,
                         return_value=self.file_patch) as patch_file,
        ):
            findings = await worker(self.task(
                "Who worked on PR #212, and summarize its code changes?",
                "Identify PR #212 participants and summarize its code changes",
            ))
        self.assertIn("PR opener: @alice", findings.summary)
        self.assertIn("Commit authors (2 commits inspected): @bob", findings.summary)
        self.assertIn("Code summary:\nThe diff replaces password", findings.summary)
        self.assertEqual(len(findings.evidence), 2)
        patch_file.assert_awaited_once()
        self.assertIn("verified_participants", model.invocations[0][-1].content)
        self.assertEqual({tool.name if hasattr(tool, "name") else tool["function"]["name"]
                          for tool in model.bound_tools}, {
            "get_pull_request", "list_pull_request_files", "get_pull_request_file_patch",
            "submit_findings",
        })

    async def test_title_requires_details_and_file_list_before_findings(self):
        model = QueuedChatModel(replies=[
            finish("A better title is Add passwordless login"),
            AIMessage(content="", tool_calls=[
                requested_tool("get_pull_request", {"number": 212}, "details"),
                requested_tool("list_pull_request_files", {"number": 212}, "files"),
            ]),
            finish("A better title is Add passwordless login"),
            AIMessage(content="", tool_calls=[requested_tool(
                "get_pull_request_file_patch",
                {"number": 212, "path": "src/auth.ts", "page": 1}, "patch",
            )]),
            finish("PR #212 changes authentication.\nSuggested titles:\n1. Add passwordless login"),
            finish("1. fix: add passwordless login\n2. feat: enable passwordless sign-in\n3. feat(auth): support passwordless login"),
        ])
        factory = Mock(return_value=model)
        worker = CodeChangesWorker(model_factory=factory)
        with (
            patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock,
                  return_value=self.details) as details,
            patch.object(GitHubClient, "list_pull_request_files", new_callable=AsyncMock,
                  return_value=self.files) as files,
            patch.object(GitHubClient, "get_pull_request_file_patch", new_callable=AsyncMock,
                  return_value=self.file_patch) as patch_file,
        ):
            findings = await worker(self.task(
                "Suggest better titles for PR #212", "Suggest better titles for PR #212"
            ))
        self.assertEqual(findings.summary, "1. fix: add passwordless login\n2. feat: enable passwordless sign-in\n3. feat(auth): support passwordless login")
        self.assertEqual(factory.call_args.args, ("medium",))
        self.assertEqual({tool.name if hasattr(tool, "name") else tool["function"]["name"]
                          for tool in model.bound_tools}, {
            "get_pull_request", "list_pull_request_files", "get_pull_request_file_patch",
            "submit_findings",
        })
        first_rejection = [m for m in model.invocations[1] if isinstance(m, ToolMessage)]
        self.assertIn("Read PR evidence", json.loads(first_rejection[0].content)["error"])
        details.assert_awaited_once_with(self.repository, 212)
        files.assert_awaited_once_with(self.repository, 212, 1)
        patch_file.assert_awaited_once_with(self.repository, 212, "src/auth.ts", 1)
        third_invocation_messages = [m for m in model.invocations[3] if isinstance(m, ToolMessage)]
        self.assertTrue(any("changed-file patch" in m.content for m in third_invocation_messages))
        final_rejection = [m for m in model.invocations[5] if isinstance(m, ToolMessage)]
        self.assertTrue(any("exactly 3 numbered" in m.content for m in final_rejection))

    async def test_http_title_answer_has_three_suggestions(self):
        model = QueuedChatModel(replies=[
            AIMessage(content="", tool_calls=[
                requested_tool("get_pull_request", {"number": 212}, "details"),
                requested_tool("list_pull_request_files", {"number": 212}, "files"),
            ]),
            AIMessage(content="", tool_calls=[requested_tool(
                "get_pull_request_file_patch",
                {"number": 212, "path": "src/auth.ts", "page": 1}, "patch",
            )]),
            finish("1. fix: add passwordless login\n2. feat: enable passwordless sign-in\n3. feat(auth): support passwordless login"),
        ])
        worker = CodeChangesWorker(model_factory=lambda _: model)
        synthesis_model = QueuedChatModel(replies=[AIMessage(content=json.dumps({
            "sections": [{"heading": "PR #212", "points": [
                {"text": "fix: add passwordless login", "source_ids": ["s1"]},
                {"text": "feat: enable passwordless sign-in", "source_ids": ["s1"]},
                {"text": "feat(auth): support passwordless login", "source_ids": ["s1"]},
            ]}],
        }))])
        plan = {"outcome": "plan", "message": None, "tasks": [{
            "id": "t1", "agent": "code_changes_analyst",
            "objective": "Summarize PR #212 and suggest better PR titles based on its changes.",
            "reasoning_tier": "medium", "depends_on": [],
        }]}
        with (
            patch("backend.agents.planning_agent.create_model_for_role",
                  return_value=planner_model(plan)),
            patch("backend.agents.execution.synthesis.create_model_for_role",
                  return_value=synthesis_model),
            patch("backend.agents.execution.code_changes_worker.CodeChangesWorker",
                  return_value=worker),
            patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock,
                         return_value=self.details),
            patch.object(GitHubClient, "list_pull_request_files", new_callable=AsyncMock,
                         return_value=self.files),
            patch.object(GitHubClient, "get_pull_request_file_patch", new_callable=AsyncMock,
                         return_value=self.file_patch),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post("/api/v1/agent/ask", json={
                    "repository_url": self.repository.normalized_url,
                    "question": "Suggest better titles for PR #212",
                })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["planning"]["tasks"][0]["objective"],
                         "Suggest better titles for PR #212")
        self.assertIn("## PR #212", response.json()["answer"])
        self.assertIn("1. fix: add passwordless login", response.json()["answer"])
        self.assertIn("3. feat(auth): support passwordless login", response.json()["answer"])
        self.assertEqual(response.json()["answer"].count(
            "[Source](https://github.com/owner/repo/pull/212)"), 1)
        self.assertEqual(response.json()["execution"]["results"][0]["findings"]["evidence"][0]["reference"],
                         "https://github.com/owner/repo/pull/212")
        context = json.loads(model.invocations[0][1].content)
        self.assertEqual(context["assigned_objective"], "Suggest better titles for PR #212")
        self.assertIn("title-only request", model.invocations[0][0].content)
        self.assertIn("Title-only output:", synthesis_model.invocations[0][0].content)

    async def test_worker_accepts_exactly_one_requested_title(self):
        model = QueuedChatModel(replies=[
            AIMessage(content="", tool_calls=[
                requested_tool("get_pull_request", {"number": 212}, "details"),
                requested_tool("list_pull_request_files", {"number": 212}, "files"),
            ]),
            AIMessage(content="", tool_calls=[requested_tool(
                "get_pull_request_file_patch",
                {"number": 212, "path": "src/auth.ts", "page": 1}, "patch",
            )]),
            finish("1. feat(auth): support passwordless login"),
        ])
        with (
            patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock,
                         return_value=self.details),
            patch.object(GitHubClient, "list_pull_request_files", new_callable=AsyncMock,
                         return_value=self.files),
            patch.object(GitHubClient, "get_pull_request_file_patch", new_callable=AsyncMock,
                         return_value=self.file_patch),
        ):
            findings = await CodeChangesWorker(model_factory=lambda _: model)(self.task(
                "Suggest one better title for PR #212", "Suggest one better title for PR #212",
            ))
        self.assertEqual(findings.summary, "1. feat(auth): support passwordless login")
        self.assertIn("exactly 1", model.invocations[0][0].content)

    async def test_explicit_summary_and_titles_does_not_force_title_only_mode(self):
        model = QueuedChatModel(replies=[
            AIMessage(content="", tool_calls=[
                requested_tool("get_pull_request", {"number": 212}, "details"),
                requested_tool("list_pull_request_files", {"number": 212}, "files"),
            ]),
            AIMessage(content="", tool_calls=[requested_tool(
                "get_pull_request_file_patch",
                {"number": 212, "path": "src/auth.ts", "page": 1}, "patch",
            )]),
            finish("PR #212 replaces password authentication. Suggested title: feat: add passkeys."),
        ])
        worker = CodeChangesWorker(model_factory=lambda _: model)
        question = "Summarize PR #212 and suggest better titles"
        with (
            patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock,
                         return_value=self.details),
            patch.object(GitHubClient, "list_pull_request_files", new_callable=AsyncMock,
                         return_value=self.files),
            patch.object(GitHubClient, "get_pull_request_file_patch", new_callable=AsyncMock,
                         return_value=self.file_patch),
        ):
            findings = await worker(self.task(question, question))
        self.assertIn("replaces password authentication", findings.summary)
        self.assertNotIn("title-only request", model.invocations[0][0].content)
        self.assertEqual(json.loads(model.invocations[0][1].content)["assigned_objective"], question)

    async def test_model_cannot_fetch_unrequested_pr(self):
        model = QueuedChatModel(replies=[
            AIMessage(content="", tool_calls=[
                requested_tool("get_pull_request", {"number": 999}, "wrong")
            ]),
            AIMessage(content="", tool_calls=[requested_tool("submit_findings", {
                "summary": "PR #212 could not be investigated.", "evidence": [],
                "uncertainties": ["No PR evidence was retrieved."],
            }, "finish")]),
        ])
        worker = CodeChangesWorker(model_factory=lambda _: model)
        with patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock,
                          return_value=self.details) as get:
            await worker(self.task("Summarize PR #212", "Summarize PR #212"))
        get.assert_awaited_once_with(self.repository, 212)
        observation = [m for m in model.invocations[1] if isinstance(m, ToolMessage)][0]
        self.assertIn("not identified", json.loads(observation.content)["error"])

    async def test_http_missing_pr_returns_correction_without_specialist_model(self):
        factory = Mock()
        worker = CodeChangesWorker(model_factory=factory)
        plan = {"outcome": "plan", "message": None, "tasks": [{
            "id": "t1", "agent": "code_changes_analyst", "objective": "Summarize PR #999",
            "reasoning_tier": "easy", "depends_on": [],
        }]}
        with (
            patch("backend.agents.planning_agent.create_model_for_role",
                  return_value=planner_model(plan)),
            patch("backend.agents.execution.code_changes_worker.CodeChangesWorker",
                  return_value=worker),
            patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock,
                         side_effect=AppError("not found", status_code=404)) as get,
            patch.object(GitHubClient, "list_pull_request_files", new_callable=AsyncMock) as files,
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post("/api/v1/agent/ask", json={
                    "repository_url": self.repository.normalized_url,
                    "question": "Summarize PR #999",
                })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["answer"],
                         "GitHub could not find PR #999 in the selected repository. "
                         "Please provide the correct PR number.")
        factory.assert_not_called()
        get.assert_awaited_once_with(self.repository, 999)
        files.assert_not_awaited()

    async def test_http_planner_executes_pr_worker(self):
        model = QueuedChatModel(replies=[
            AIMessage(content="", tool_calls=[requested_tool(
                "get_pull_request", {"number": 212}, "details"
            )]),
            finish("PR #212 contains two commits by @alice"),
        ])
        worker = CodeChangesWorker(model_factory=lambda _: model)
        plan = {"outcome": "plan", "message": None, "tasks": [{
            "id": "t1", "agent": "code_changes_analyst", "objective": "Summarize PR #212",
            "reasoning_tier": "easy", "depends_on": [],
        }]}
        with (
            patch("backend.agents.planning_agent.create_model_for_role",
                  return_value=planner_model(plan)),
            patch("backend.agents.execution.code_changes_worker.CodeChangesWorker",
                  return_value=worker),
            patch.object(GitHubClient, "get_pull_request", new_callable=AsyncMock,
                  return_value=self.details),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post("/api/v1/agent/ask", json={
                    "repository_url": self.repository.normalized_url,
                    "question": "Summarize PR #212",
                })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "answered")
        self.assertEqual(response.json()["execution"]["results"][0]["status"], "completed")
        self.assertIn("two commits", response.json()["answer"])


if __name__ == "__main__":
    unittest.main()
