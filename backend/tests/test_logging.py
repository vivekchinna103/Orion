import io
import json
import unittest

from fastapi.testclient import TestClient

from backend.main import app
from backend.logging_config import logger, step


class LoggingTests(unittest.TestCase):
    def setUp(self):
        self.stream = io.StringIO()
        self.handler = logger.handlers[0]
        self.previous = self.handler.setStream(self.stream)

    def tearDown(self):
        self.handler.setStream(self.previous)

    def test_request_correlation_and_validation(self):
        with TestClient(app) as client:
            response = client.get('/health')
            self.assertEqual(response.status_code, 200)
            records = [json.loads(line) for line in self.stream.getvalue().splitlines()]
            self.assertTrue(records)
            self.assertTrue(all(r['request_id'] == response.headers['X-Request-ID'] for r in records))
            invalid = client.post('/api/v1/agent/ask', json={})
            self.assertEqual(invalid.status_code, 422)
            self.assertNotEqual(invalid.headers['X-Request-ID'], response.headers['X-Request-ID'])
            records = [json.loads(line) for line in self.stream.getvalue().splitlines()]
            self.assertTrue(any(r.get('status_code') == 422 and r['level'] == 'WARNING' for r in records))

    def test_exception_location_without_sensitive_message(self):
        with self.assertRaises(ValueError):
            with step('test.failure'):
                raise ValueError('secret-sentinel')
        output = self.stream.getvalue()
        self.assertNotIn('secret-sentinel', output)
        record = json.loads(output.splitlines()[-1])
        self.assertEqual(record['error_type'], 'ValueError')
        self.assertTrue(record['frames'])
        self.assertEqual(record['event'], 'test.failure.failed')
