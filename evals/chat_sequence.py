"""Run an opt-in, sequential live conversation against the local chat API."""

import argparse
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from urllib.parse import urlparse
from uuid import UUID

import httpx
from dotenv import load_dotenv


DEFAULT_BASE_URL = "http://127.0.0.1:8000"
DEFAULT_QUESTIONS_FILE = Path(__file__).with_name("chat_questions.example.json")
DEFAULT_REPORT_DIR = Path(__file__).with_name("reports")


def load_questions(path: Path) -> list[str]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, list) or not value:
        raise ValueError("Questions file must contain a non-empty JSON array of strings.")
    if any(not isinstance(item, str) or not item.strip() or len(item) > 4000 for item in value):
        raise ValueError("Each question must be a non-empty string of at most 4,000 characters.")
    return value


def validate_base_url(value: str) -> str:
    parsed = urlparse(value)
    if (
        parsed.scheme not in ("http", "https")
        or parsed.hostname not in ("localhost", "127.0.0.1", "::1")
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Base URL must be a localhost HTTP(S) origin without credentials or a path.")
    return value.rstrip("/")


def _payload(response: httpx.Response, expected_status: int) -> dict:
    try:
        data = response.json()
    except ValueError as error:
        raise RuntimeError(f"HTTP {response.status_code}: response was not JSON.") from error
    if response.status_code != expected_status:
        detail = data.get("detail") if isinstance(data, dict) else None
        raise RuntimeError(f"HTTP {response.status_code}: {detail or 'request failed'}")
    if not isinstance(data, dict):
        raise RuntimeError("The API returned an unexpected response shape.")
    return data


def save_report(path: Path, report: dict) -> None:
    """Save machine-readable results and a companion manual-review document."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    markdown = path.with_suffix(".md")
    lines = [
        "# Chat sequence evaluation",
        "",
        f"- Repository: {report['repository_url']}",
        f"- Chat ID: {report['chat_id']}",
        f"- Started (UTC): {report['started_at']}",
        f"- Requests returned: {len([step for step in report['steps'] if 'answer' in step])}/{report['question_count']}",
        f"- Run status: {report['status']}",
        "",
        "Review each answer against the linked GitHub evidence. HTTP success and agent completion do not prove factual correctness.",
        "",
    ]
    for step in report["steps"]:
        lines.extend([
            f"## Question {step['step']}",
            "",
            f"**Question:** {step['question']}",
            "",
            f"**Status:** {step['status']} | **Agents:** {', '.join(step.get('destination_agents', [])) or 'none'} | **Duration:** {step['duration_seconds']}s",
            "",
            "**Answer:**",
            "",
            step.get("answer") or f"Request failed: {step.get('error', 'unknown error')}",
            "",
            "**Reviewer verdict:** [ ] Correct  [ ] Incomplete  [ ] Unsupported  [ ] Wrong",
            "",
            "**Evidence / notes:**",
            "",
        ])
    markdown.write_text("\n".join(lines), encoding="utf-8")


async def run_sequence(
    client: httpx.AsyncClient,
    repository_url: str,
    questions: list[str],
    *,
    chat_id: UUID | None = None,
    report_file: Path | None = None,
) -> UUID:
    """One request at a time; the same chat ID is used throughout."""
    if chat_id is None:
        created = _payload(
            await client.post("/api/v1/chats", json={"repository_url": repository_url}), 201,
        )
        chat_id = UUID(created["id"])
        print(f"Created chat: {chat_id}", flush=True)
    else:
        reopened = _payload(await client.get(f"/api/v1/chats/{chat_id}"), 200)
        if reopened.get("repository_url", "").rstrip("/").casefold() != repository_url.rstrip("/").casefold():
            raise ValueError("The existing chat belongs to a different repository.")
        print(f"Using existing chat: {chat_id}", flush=True)

    report = {
        "repository_url": repository_url,
        "chat_id": str(chat_id),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "question_count": len(questions),
        "status": "running",
        "steps": [],
    }
    if report_file is not None:
        save_report(report_file, report)

    for index, question in enumerate(questions, start=1):
        started = perf_counter()
        try:
            response = await client.post(
                f"/api/v1/chats/{chat_id}/messages", json={"question": question},
            )
            data = _payload(response, 200)
            result = data.get("result") or {}
            answer = data.get("assistant_message") or {}
            if not isinstance(result, dict) or not isinstance(answer, dict) or "content" not in answer:
                raise RuntimeError("The chat API returned an unexpected answer shape.")
            step = {
                "step": index,
                "chat_id": str(chat_id),
                "question": question,
                "status": result.get("status"),
                "destination_agents": [
                    task.get("agent") for task in (result.get("planning") or {}).get("tasks", [])
                ],
                "task_statuses": [
                    task.get("status") for task in (result.get("execution") or {}).get("results", [])
                ],
                "task_errors": [
                    task.get("error") for task in (result.get("execution") or {}).get("results", [])
                ],
                "duration_seconds": round(perf_counter() - started, 2),
                "request_id": response.headers.get("X-Request-ID"),
                "answer": answer["content"],
            }
        except (httpx.HTTPError, RuntimeError, ValueError) as error:
            report["steps"].append({
                "step": index, "question": question, "status": "failed",
                "duration_seconds": round(perf_counter() - started, 2),
                "error": str(error),
            })
            report["status"] = "failed"
            if report_file is not None:
                save_report(report_file, report)
            raise
        report["steps"].append(step)
        if report_file is not None:
            save_report(report_file, report)
        # Windows consoles may use cp1252; keep stdout printable while the
        # UTF-8 report retains the original answer and source text.
        print(json.dumps(step, ensure_ascii=True, indent=2), flush=True)
        if "rate_limited" in step["task_errors"]:
            report["status"] = "blocked_rate_limit"
            if report_file is not None:
                save_report(report_file, report)
            raise RuntimeError("GitHub API rate limit was reached; stopped before the next question.")
    report["status"] = ("completed_with_failures" if any(
        step.get("status") in ("failed", "partially_answered", "not_available")
        or any(status in ("failed", "blocked") for status in step.get("task_statuses", []))
        for step in report["steps"]
    ) else "completed")
    if report_file is not None:
        save_report(report_file, report)
    return chat_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Authorize billable model and GitHub requests")
    parser.add_argument("--repository-url", default="https://github.com/fastapi/fastapi")
    parser.add_argument("--questions-file", type=Path, default=DEFAULT_QUESTIONS_FILE)
    parser.add_argument("--chat-id", type=UUID, help="Resume an existing chat instead of creating one")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--report-file", type=Path, help="JSON report path; a Markdown review copy is saved beside it")
    args = parser.parse_args()
    if not args.live:
        parser.error("Add --live to make billable model and GitHub requests.")
    try:
        questions = load_questions(args.questions_file)
        base_url = validate_base_url(args.base_url)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    load_dotenv()
    if os.getenv("CHAT_LOCAL_MODE", "false").lower() != "true":
        parser.error("Set CHAT_LOCAL_MODE=true in .env and restart the API server.")
    token = os.getenv("CHAT_LOCAL_TOKEN", "")
    if len(token) < 32 or token.startswith("replace-"):
        parser.error("Set a real CHAT_LOCAL_TOKEN of at least 32 characters in .env.")

    async def _run() -> None:
        report_file = args.report_file or DEFAULT_REPORT_DIR / (
            f"chat-sequence-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}.json"
        )
        if report_file.exists() or report_file.with_suffix(".md").exists():
            raise ValueError("The report path already exists; choose a new --report-file path.")
        print(f"Evaluation report: {report_file} (and {report_file.with_suffix('.md')})", flush=True)
        async with httpx.AsyncClient(
            base_url=base_url,
            headers={"X-Local-Chat-Token": token},
            timeout=httpx.Timeout(300.0),
        ) as client:
            await run_sequence(
                client, args.repository_url, questions, chat_id=args.chat_id,
                report_file=report_file,
            )

    try:
        asyncio.run(_run())
    except (httpx.HTTPError, RuntimeError, ValueError) as error:
        parser.exit(1, f"Chat sequence stopped: {error}\n")


if __name__ == "__main__":
    main()
