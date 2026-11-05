"""Offline checks for common failures and the public API error boundary."""

import base64
import io
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from backend.errors import AppError
from backend.github.client import GitHubClient
from backend.logging_config import logger
from backend.main import app
from backend.repository_urls import ParsedRepositoryUrl


class ErrorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stream = io.StringIO()
        self.handler = logger.handlers[0]
        previous = self.handler.setStream(self.stream)
        self.addCleanup(self.handler.setStream, previous)
        self.environment = patch.dict('os.environ', {'GITHUB_TOKEN': ''})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.repository = ParsedRepositoryUrl('owner', 'repo')

    async def test_github_statuses_are_consistent_across_all_read_tools(self):
        cases = [(404, {}, 404), (429, {}, 429),
                 (403, {'x-ratelimit-remaining': '0'}, 429),
                 (403, {'retry-after': '60'}, 429), (500, {}, 502)]
        async with GitHubClient() as client:
            for status, headers, expected in cases:
                response = httpx.Response(status, headers=headers, json={'message': 'secret-sentinel'})
                for method, args in [
                    (client.get_repository_metadata, (self.repository,)),
                    (client.get_directory_contents, (self.repository, '')),
                    (client.get_file_content, (self.repository, 'README.md')),
                ]:
                    with self.subTest(status=status, method=method.__name__):
                        with patch.object(client._client, 'get', AsyncMock(return_value=response)):
                            with self.assertRaises(AppError) as raised:
                                await method(*args)
                        self.assertEqual(raised.exception.status_code, expected)
                        self.assertNotIn('secret-sentinel', raised.exception.detail)

    async def test_github_404_explains_private_repository_authentication(self):
        response = httpx.Response(404, json={'message': 'Not Found'})
        async with GitHubClient() as client:
            with patch.object(client._client, 'get', AsyncMock(return_value=response)):
                with self.assertRaises(AppError) as raised:
                    await client.get_repository_metadata(self.repository)
        self.assertIn('private', raised.exception.detail)
        self.assertIn('attach', raised.exception.detail)
        self.assertIn('personal access token', raised.exception.detail)

        with patch.dict('os.environ', {'GITHUB_TOKEN': 'configured-token'}):
            async with GitHubClient() as client:
                with patch.object(client._client, 'get', AsyncMock(return_value=response)):
                    with self.assertRaises(AppError) as authenticated:
                        await client.get_repository_metadata(self.repository)
        self.assertIn('private', authenticated.exception.detail)
        self.assertIn('token is valid', authenticated.exception.detail)
        self.assertIn('read access', authenticated.exception.detail)

    async def test_transport_and_invalid_json_are_safe_gateway_errors(self):
        async with GitHubClient() as client:
            for mock_get in [
                AsyncMock(side_effect=httpx.ReadTimeout('secret-sentinel')),
                AsyncMock(return_value=httpx.Response(200, content=b'secret-sentinel')),
            ]:
                with patch.object(client._client, 'get', mock_get):
                    with self.assertRaises(AppError) as raised:
                        await client.get_repository_metadata(self.repository)
                self.assertEqual(raised.exception.status_code, 502)
                self.assertNotIn('secret-sentinel', raised.exception.detail)
        self.assertNotIn('secret-sentinel', self.stream.getvalue())

    async def test_file_outcomes_and_decode_failure(self):
        cases = [
            ([], 'not_a_file'),
            ({'type': 'file', 'size': 1_000_001}, 'too_large'),
            ({'type': 'file', 'size': 1, 'encoding': 'base64', 'content': '/w=='}, 'binary'),
            ({'type': 'file', 'size': 6, 'encoding': 'base64',
              'content': base64.b64encode(b'hello\n').decode() + '\n'}, 'available'),
        ]
        async with GitHubClient() as client:
            for data, expected in cases:
                with patch.object(client._client, 'get', AsyncMock(return_value=httpx.Response(200, json=data))):
                    result = await client.get_file_content(self.repository, 'README.md')
                self.assertEqual(result.content_status, expected)
                if expected == 'available':
                    self.assertEqual(result.content, 'hello\n')
            data = {'type': 'file', 'size': 4, 'encoding': 'base64', 'content': '!!!!'}
            with patch.object(client._client, 'get', AsyncMock(return_value=httpx.Response(200, json=data))):
                with self.assertRaises(AppError) as raised:
                    await client.get_file_content(self.repository, 'README.md')
                self.assertEqual(raised.exception.status_code, 502)

    async def test_shared_http_mapping_and_unexpected_errors(self):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            for status in (404, 422, 429, 502, 503):
                with patch('backend.api.get_repository_metadata', AsyncMock(side_effect=AppError('Safe message', status_code=status))):
                    response = await client.post('/api/v1/repositories/inspect', json={
                        'repository_url': 'https://github.com/owner/repo',
                    })
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json(), {'detail': 'Safe message'})
                self.assertIn('X-Request-ID', response.headers)

            with patch('backend.api.get_repository_metadata', AsyncMock(side_effect=RuntimeError('secret-sentinel'))):
                response = await client.post('/api/v1/repositories/inspect', json={
                    'repository_url': 'https://github.com/owner/repo',
                })
            self.assertEqual(response.status_code, 500)
            self.assertNotIn('secret-sentinel', response.text)
            records = [json.loads(line) for line in self.stream.getvalue().splitlines()]
            failure = next(r for r in records if r['event'] == 'http.request.failed')
            self.assertEqual(failure['request_id'], response.headers['X-Request-ID'])
            self.assertEqual(failure['error_type'], 'RuntimeError')
            self.assertNotIn('secret-sentinel', self.stream.getvalue())

    async def test_invalid_repository_or_path_returns_422(self):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            with patch('backend.github.client.httpx.AsyncClient.get', AsyncMock()) as github:
                for url, path in [('https://gitlab.com/owner/repo', ''),
                                  ('https://[', ''),
                                  ('https://github.com/owner/repo', '../secret'),
                                  ('https://github.com/owner/repo', '')]:
                    response = await client.post('/api/v1/repositories/file', json={
                        'repository_url': url, 'path': path,
                    })
                    self.assertEqual(response.status_code, 422)
                github.assert_not_awaited()
