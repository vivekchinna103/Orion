import json
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import httpx

from evals.chat_sequence import load_questions, run_sequence, validate_base_url


class ChatSequenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_answered_http_with_failed_question_marks_run_incomplete(self):
        chat_id = uuid4()
        replies = iter((
            {"status": "answered", "execution": {"results": [{"status": "completed"}]}},
            {"status": "failed", "execution": {"results": [
                {"status": "failed", "error": "worker_failed"},
            ]}},
        ))

        def respond(request):
            if request.url.path == "/api/v1/chats":
                return httpx.Response(201, json={"id": str(chat_id)})
            result = next(replies)
            return httpx.Response(200, json={
                "assistant_message": {"content": "Answer"}, "result": result,
            })

        with tempfile.NamedTemporaryFile(
            dir=Path(__file__).resolve().parents[1] / "data", suffix=".json", delete=False,
        ) as temporary:
            report_file = Path(temporary.name)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond),
                                         base_url="http://localhost") as client:
                await run_sequence(client, "https://github.com/example/repo",
                                   ["First?", "Second?"], report_file=report_file)
            report = json.loads(report_file.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "completed_with_failures")
            self.assertIn("Run status: completed_with_failures",
                          report_file.with_suffix(".md").read_text(encoding="utf-8"))
        finally:
            report_file.unlink(missing_ok=True)
            report_file.with_suffix(".md").unlink(missing_ok=True)

    async def test_questions_are_sent_sequentially_to_one_chat(self):
        chat_id = uuid4()
        seen = []

        def respond(request):
            seen.append((request.method, request.url.path))
            self.assertEqual(request.headers["X-Local-Chat-Token"], "test-token")
            if request.url.path == "/api/v1/chats":
                return httpx.Response(201, json={"id": str(chat_id)})
            question = json.loads(request.content)["question"]
            return httpx.Response(200, json={
                "assistant_message": {"content": f"Answer to {question}"},
                "result": {"status": "answered"},
            })

        with tempfile.NamedTemporaryFile(
            dir=Path(__file__).resolve().parents[1] / "data", suffix=".json", delete=False,
        ) as temporary:
            report_file = Path(temporary.name)
        try:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(respond), base_url="http://localhost",
                headers={"X-Local-Chat-Token": "test-token"},
            ) as client:
                returned = await run_sequence(
                    client, "https://github.com/example/repo", ["First?", "Second?"],
                    report_file=report_file,
                )
            report = json.loads(report_file.read_text(encoding="utf-8"))
            review = report_file.with_suffix(".md").read_text(encoding="utf-8")
            self.assertEqual(report["status"], "completed")
            self.assertEqual(len(report["steps"]), 2)
            self.assertEqual(report["steps"][1]["answer"], "Answer to Second?")
            self.assertIn("Reviewer verdict", review)
            self.assertIn("Answer to First?", review)
        finally:
            report_file.unlink(missing_ok=True)
            report_file.with_suffix(".md").unlink(missing_ok=True)
        self.assertEqual(returned, chat_id)
        self.assertEqual(seen, [
            ("POST", "/api/v1/chats"),
            ("POST", f"/api/v1/chats/{chat_id}/messages"),
            ("POST", f"/api/v1/chats/{chat_id}/messages"),
        ])

    async def test_http_failure_stops_before_next_question(self):
        chat_id = uuid4()
        seen = []

        def respond(request):
            seen.append(request.url.path)
            if request.url.path == "/api/v1/chats":
                return httpx.Response(201, json={"id": str(chat_id)})
            return httpx.Response(503, json={"detail": "temporarily unavailable"})

        with tempfile.NamedTemporaryFile(
            dir=Path(__file__).resolve().parents[1] / "data", suffix=".json", delete=False,
        ) as temporary:
            report_file = Path(temporary.name)
        try:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(respond), base_url="http://localhost",
            ) as client:
                with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
                    await run_sequence(
                        client, "https://github.com/example/repo", ["First?", "Second?"],
                        report_file=report_file,
                    )
            report = json.loads(report_file.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["steps"][0]["error"], "HTTP 503: temporarily unavailable")
            self.assertTrue(report_file.with_suffix(".md").exists())
        finally:
            report_file.unlink(missing_ok=True)
            report_file.with_suffix(".md").unlink(missing_ok=True)
        self.assertEqual(len(seen), 2)

    async def test_rate_limit_status_stops_sequence_and_saves_report(self):
        chat_id = uuid4()
        seen = []

        def respond(request):
            seen.append(request.url.path)
            if request.url.path == "/api/v1/chats":
                return httpx.Response(201, json={"id": str(chat_id)})
            return httpx.Response(200, json={
                "assistant_message": {"content": "GitHub evidence was unavailable."},
                "result": {"status": "not_available", "execution": {"results": [
                    {"status": "failed", "error": "rate_limited"},
                ]}},
            })

        with tempfile.NamedTemporaryFile(
            dir=Path(__file__).resolve().parents[1] / "data", suffix=".json", delete=False,
        ) as temporary:
            report_file = Path(temporary.name)
        try:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(respond), base_url="http://localhost",
            ) as client:
                with self.assertRaisesRegex(RuntimeError, "rate limit"):
                    await run_sequence(
                        client, "https://github.com/example/repo", ["First?", "Second?"],
                        report_file=report_file,
                    )
            report = json.loads(report_file.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "blocked_rate_limit")
            self.assertEqual(report["steps"][0]["status"], "not_available")
            self.assertEqual(len(seen), 2)
        finally:
            report_file.unlink(missing_ok=True)
            report_file.with_suffix(".md").unlink(missing_ok=True)

    async def test_existing_chat_is_reopened_without_creating_another(self):
        chat_id = uuid4()
        seen = []

        def respond(request):
            seen.append((request.method, request.url.path))
            if request.method == "GET":
                return httpx.Response(200, json={
                    "repository_url": "https://github.com/example/repo",
                })
            return httpx.Response(200, json={
                "assistant_message": {"content": "Answer"},
                "result": {"status": "answered"},
            })

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(respond), base_url="http://localhost",
        ) as client:
            await run_sequence(
                client, "https://github.com/example/repo", ["Next question?"],
                chat_id=chat_id,
            )
        self.assertEqual(seen, [
            ("GET", f"/api/v1/chats/{chat_id}"),
            ("POST", f"/api/v1/chats/{chat_id}/messages"),
        ])

    def test_base_url_rejects_remote_token_destination(self):
        self.assertEqual(validate_base_url("http://127.0.0.1:8000/"), "http://127.0.0.1:8000")
        with self.assertRaises(ValueError):
            validate_base_url("https://example.com")

    def test_questions_file_requires_nonempty_list(self):
        directory = Path(__file__).resolve().parents[1] / "data"
        with tempfile.NamedTemporaryFile(dir=directory, suffix=".json", delete=False) as temporary:
            path = Path(temporary.name)
        try:
            path.write_text("[]", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_questions(path)
            path.write_text('["First?", "Second?"]', encoding="utf-8")
            self.assertEqual(load_questions(path), ["First?", "Second?"])
        finally:
            path.unlink(missing_ok=True)
