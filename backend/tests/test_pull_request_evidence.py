"""Offline checks for normalized, repository-bound PR evidence."""

import unittest
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from backend.errors import AppError
from backend.github.client import GitHubClient
from backend.repository_urls import ParsedRepositoryUrl
from backend.tools.pull_requests import bind_pull_request_tools


class PullRequestEvidenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.repository = ParsedRepositoryUrl(owner="example", repository="project")

    async def test_details_include_snapshot_and_recorded_count(self):
        response = {
            "number": 212, "title": "Login", "body": "x" * 8_001,
            "state": "closed", "draft": False, "merged_at": "2026-10-13T10:00:00Z",
            "user": {"login": "alice"}, "base": {"ref": "main", "sha": "base-sha"},
            "head": {"ref": "feature/login", "sha": "head-sha"},
            "commits": 3, "changed_files": 2, "additions": 20, "deletions": 4,
            "html_url": "https://github.com/example/project/pull/212",
        }
        async with GitHubClient() as client:
            with patch.object(client, "_get", new_callable=AsyncMock, return_value=response) as get:
                evidence = await client.get_pull_request(self.repository, 212)
        self.assertEqual(evidence.author_username, "alice")
        self.assertEqual(evidence.commit_count, 3)
        self.assertEqual(len(evidence.body), 8_000)
        self.assertTrue(evidence.body_truncated)
        self.assertEqual(evidence.head_sha, "head-sha")
        self.assertTrue(evidence.merged)
        get.assert_awaited_once_with("/repos/example/project/pulls/212")

    async def test_commits_have_linked_username_and_unlinked_author_name(self):
        response = [{
            "sha": "abc123", "html_url": "https://github.com/example/project/commit/abc123",
            "author": None, "committer": {"login": "integrator"},
            "commit": {"author": {"name": "Unlinked Author", "date": "2026-10-12T10:00:00Z"},
                       "message": "fix"},
        }]
        async with GitHubClient() as client:
            with patch.object(client, "_get", new_callable=AsyncMock, return_value=response):
                page = await client.list_pull_request_commits(self.repository, 212)
        self.assertEqual(page.kind, "commits")
        self.assertIsNone(page.next_page)
        self.assertIsNone(page.items[0].author_username)
        self.assertEqual(page.items[0].author_name, "Unlinked Author")
        self.assertEqual(page.items[0].committer_username, "integrator")
        self.assertFalse(page.items[0].message_truncated)

    async def test_file_listing_excludes_patch_but_selected_patch_is_available(self):
        response = [{
            "filename": "src/auth.ts", "previous_filename": None, "status": "modified",
            "additions": 2, "deletions": 1, "changes": 3, "sha": "blob-sha",
            "blob_url": "https://github.com/example/project/blob/head/src/auth.ts",
            "patch": "@@ -1 +1,2 @@\n-old\n+new",
        }]
        async with GitHubClient() as client:
            with patch.object(client, "_get", new_callable=AsyncMock, return_value=response):
                page = await client.list_pull_request_files(self.repository, 212)
                selected = await client.get_pull_request_file_patch(
                    self.repository, 212, "src/auth.ts"
                )
        self.assertTrue(page.items[0].patch_available)
        self.assertNotIn("patch", page.items[0].model_dump())
        self.assertEqual(selected.patch_status, "available")
        self.assertIn("+new", selected.patch)

    async def test_missing_and_oversized_patches_are_explicit(self):
        base = {
            "filename": "image.png", "blob_url": "https://github.com/example/project/blob/head/image.png"
        }
        async with GitHubClient() as client:
            with patch.object(client, "_get", new_callable=AsyncMock, return_value=[base]):
                missing = await client.get_pull_request_file_patch(self.repository, 212, "image.png")
            with patch.object(client, "_get", new_callable=AsyncMock,
                              return_value=[{**base, "patch": "x" * 20_001}]):
                large = await client.get_pull_request_file_patch(self.repository, 212, "image.png")
        self.assertEqual(missing.patch_status, "unavailable")
        self.assertIsNone(missing.patch)
        self.assertEqual(large.patch_status, "too_large")
        self.assertIsNone(large.patch)

    async def test_reviews_and_two_comment_sources_are_separate(self):
        review = {"user": {"login": "reviewer"}, "state": "APPROVED",
                  "submitted_at": "2026-10-13T10:00:00Z", "html_url": "https://github.com/review"}
        comment = {"user": {"login": "commenter"}, "body": "Please check this",
                   "created_at": "2026-10-13T10:00:00Z", "html_url": "https://github.com/comment",
                   "path": "src/auth.ts"}
        async with GitHubClient() as client:
            with patch.object(client, "_get", new_callable=AsyncMock, return_value=[review]):
                reviews = await client.list_pull_request_reviews(self.repository, 212)
            with patch.object(client, "_get", new_callable=AsyncMock, return_value=[comment]) as get:
                conversation = await client.list_pull_request_comments(self.repository, 212)
                inline = await client.list_pull_request_comments(
                    self.repository, 212, review_comments=True
                )
                self.assertEqual(get.await_args_list[0].args[0],
                                 "/repos/example/project/issues/212/comments")
                self.assertEqual(get.await_args_list[1].args[0],
                                 "/repos/example/project/pulls/212/comments")
        self.assertEqual(reviews.items[0].username, "reviewer")
        self.assertEqual(conversation.items[0].username, "commenter")
        self.assertIsNone(conversation.items[0].path)
        self.assertEqual(inline.items[0].path, "src/auth.ts")
        self.assertFalse(inline.items[0].body_truncated)

    async def test_large_comment_is_explicitly_truncated(self):
        comment = {"user": {"login": "reviewer"}, "body": "x" * 2_001,
                   "created_at": "2026-10-13T10:00:00Z", "html_url": "https://github.com/comment"}
        async with GitHubClient() as client:
            with patch.object(client, "_get", new_callable=AsyncMock, return_value=[comment]):
                page = await client.list_pull_request_comments(self.repository, 212)
        self.assertEqual(len(page.items[0].body), 2_000)
        self.assertTrue(page.items[0].body_truncated)

    async def test_page_boundary_and_invalid_inputs(self):
        async with GitHubClient() as client:
            with patch.object(client, "_get", new_callable=AsyncMock, return_value=[]):
                with self.assertRaises(AppError):
                    await client.list_pull_request_files(self.repository, 212, page=31)
                with self.assertRaises(AppError):
                    await client.get_pull_request(self.repository, 0)
        tools = {tool.name: tool for tool in bind_pull_request_tools(self.repository)}
        self.assertEqual(len(tools), 7)
        with self.assertRaises(ValidationError):
            tools["get_pull_request"].args_schema.model_validate({"number": 212, "repository": "other"})
        with self.assertRaises(ValidationError):
            tools["list_pull_request_files"].args_schema.model_validate({"number": 212, "page": 0})


if __name__ == "__main__":
    unittest.main()
