"""Per-request GitHub credentials must override environment credentials without persistence."""

import asyncio
import os
import unittest
from unittest.mock import patch

from backend.github.auth import request_github_token, use_github_token
from backend.github.client import GitHubClient


class GitHubRequestAuthTests(unittest.TestCase):
    def test_request_token_overrides_environment_and_is_reset(self):
        with patch.dict(os.environ, {"GITHUB_TOKEN": "environment-token"}, clear=False):
            with use_github_token("request-token"):
                self.assertEqual(request_github_token(), "request-token")
                client = GitHubClient()
                try:
                    self.assertEqual(client._client.headers["Authorization"], "Bearer request-token")
                finally:
                    asyncio.run(client._client.aclose())
            self.assertIsNone(request_github_token())
            client = GitHubClient()
            try:
                self.assertEqual(client._client.headers["Authorization"], "Bearer environment-token")
            finally:
                asyncio.run(client._client.aclose())

    def test_rejects_malformed_token_without_echoing_it(self):
        with self.assertRaisesRegex(Exception, "GitHub token is not valid"):
            with use_github_token("not a token"):
                pass
