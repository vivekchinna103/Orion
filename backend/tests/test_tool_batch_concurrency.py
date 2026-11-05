"""Offline regressions for bounded, dependency-safe specialist tool batches."""

import asyncio
import unittest
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from backend.agents.commit_changes_agent import CommitChangesAnalyst
from backend.agents.issue_agent import IssueInvestigator
from backend.agents.tool_investigator import ToolInvestigator
from backend.errors import AppError
from backend.github.client import GitHubClient
from backend.models import FileContent
from backend.repository_urls import ParsedRepositoryUrl


def call(name: str, identifier: str, **arguments: Any) -> dict[str, Any]:
    return {"name": name, "args": arguments, "id": identifier, "type": "tool_call"}


class ReplyModel:
    def __init__(self, calls: list[dict[str, Any]]) -> None:
        self.replies = [AIMessage(content="", tool_calls=calls), AIMessage(content="done")]
        self.invocations: list[list] = []

    def bind_tools(self, _tools):
        return self

    async def ainvoke(self, messages):
        self.invocations.append(list(messages))
        return self.replies.pop(0)


class ProbeInvestigator(ToolInvestigator):
    _PARALLEL_READ_TOOLS = frozenset({"first", "second", "read", "fatal", "slow-a", "slow-b"})

    def __init__(self, handler: Callable[[str, dict], Awaitable[dict]]) -> None:
        self._handler = handler
        self._tools = {name: object() for name in ("first", "second", "read", "fatal", "slow-a", "slow-b")}

    async def _execute_tool(self, name: str, arguments: dict) -> dict:
        return await self._handler(name, arguments)


def observations(model: ReplyModel) -> list[ToolMessage]:
    return [message for message in model.invocations[-1] if isinstance(message, ToolMessage)]


class Dumpable:
    def model_dump(self, *, mode: str) -> dict:
        return {"number": 25, "url": "https://github.com/example/project/pull/25"}


class IssueClient:
    async def list_issue_timeline(self, repository, number: int, page: int) -> dict:
        await asyncio.sleep(0.04)
        return {"page": page, "next_page": None, "items": [{
            "source_is_pull_request": True,
            "source_number": 25,
            "source_url": f"{repository.normalized_url}/pull/25",
        }]}

    async def get_pull_request(self, repository, number: int) -> Dumpable:
        return Dumpable()


class CommitClient:
    _validate_commit_sha = staticmethod(GitHubClient._validate_commit_sha)
    _normalize_file_path = staticmethod(GitHubClient._normalize_file_path)

    def __init__(self, child: str, parent: str) -> None:
        self.child = child
        self.parent = parent

    async def get_commit_details(self, repository, sha: str) -> dict:
        await asyncio.sleep(0.04)
        return {"sha": self.child, "parents": [self.parent]}

    async def get_file_content(self, repository, path: str, *, ref: str) -> FileContent:
        return FileContent(path=path, size_bytes=4, content="text", content_status="available")


class ToolBatchConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_messages_keep_model_call_order_when_completion_reverses(self):
        completed: list[str] = []

        async def handler(name: str, _arguments: dict) -> dict:
            await asyncio.sleep(0.04 if name == "first" else 0.005)
            completed.append(name)
            return {"name": name}

        model = ReplyModel([call("first", "one"), call("second", "two")])
        await ProbeInvestigator(handler)._run([HumanMessage(content="read")], model=model)

        self.assertEqual(completed, ["second", "first"])
        self.assertEqual([item.tool_call_id for item in observations(model)], ["one", "two"])

    async def test_at_most_three_calls_run_together(self):
        started_three = asyncio.Event()
        release = asyncio.Event()
        active = launched = high_water = 0

        async def handler(_name: str, _arguments: dict) -> dict:
            nonlocal active, launched, high_water
            active += 1
            launched += 1
            high_water = max(high_water, active)
            if launched == 3:
                started_three.set()
            try:
                await release.wait()
                return {"ok": True}
            finally:
                active -= 1

        model = ReplyModel([call("read", str(index)) for index in range(5)])
        run = asyncio.create_task(ProbeInvestigator(handler)._run([HumanMessage(content="read")], model=model))
        try:
            await asyncio.wait_for(started_three.wait(), timeout=1)
            self.assertEqual(launched, 3)
            self.assertEqual(active, 3)
        finally:
            release.set()
            await asyncio.wait_for(run, timeout=1)
        self.assertEqual(high_water, 3)

    async def test_issue_timeline_authorizes_linked_pr_before_later_read(self):
        repository = ParsedRepositoryUrl(owner="example", repository="project")
        model = ReplyModel([
            call("list_issue_timeline", "timeline", page=1),
            call("get_linked_pull_request", "linked", number=25),
        ])
        agent = IssueInvestigator(repository, 10, IssueClient(), model)
        await agent._run([HumanMessage(content="check linked PR")])

        results = observations(model)
        self.assertEqual([item.tool_call_id for item in results], ["timeline", "linked"])
        self.assertEqual([item.status for item in results], ["success", "success"])

    async def test_commit_details_authorize_parent_snapshot_before_later_read(self):
        repository = ParsedRepositoryUrl(owner="example", repository="project")
        child, parent = "a" * 40, "b" * 40
        model = ReplyModel([
            call("get_commit", "details", sha=child),
            call("get_file_at_commit", "parent", sha=parent, path="README.md"),
        ])
        agent = CommitChangesAnalyst(
            repository, allowed_shas=frozenset({child}), model=model,
            client=CommitClient(child, parent),
        )
        await agent._run([HumanMessage(content="compare with parent")], model=model)

        results = observations(model)
        self.assertEqual([item.tool_call_id for item in results], ["details", "parent"])
        self.assertEqual([item.status for item in results], ["success", "success"])

    async def test_rate_limit_cancels_and_drains_other_calls(self):
        all_started = asyncio.Event()
        stop = asyncio.Event()
        active = started = 0
        cancelled: set[str] = set()

        async def handler(name: str, _arguments: dict) -> dict:
            nonlocal active, started
            active += 1
            started += 1
            if started == 3:
                all_started.set()
            try:
                if name == "fatal":
                    await all_started.wait()
                    return {"error": "quota", "status_code": 429}
                await stop.wait()
                return {"ok": True}
            except asyncio.CancelledError:
                cancelled.add(name)
                raise
            finally:
                active -= 1

        model = ReplyModel([call("fatal", "fatal"), call("slow-a", "a"), call("slow-b", "b")])
        try:
            with self.assertRaises(AppError) as failure:
                await asyncio.wait_for(
                    ProbeInvestigator(handler)._run([HumanMessage(content="read")], model=model),
                    timeout=1,
                )
            self.assertEqual(failure.exception.status_code, 429)
            self.assertEqual(active, 0)
            self.assertEqual(cancelled, {"slow-a", "slow-b"})
        finally:
            stop.set()

    async def test_cancelling_run_drains_in_flight_calls(self):
        all_started = asyncio.Event()
        release = asyncio.Event()
        active = started = 0
        cancelled: set[str] = set()

        async def handler(name: str, _arguments: dict) -> dict:
            nonlocal active, started
            active += 1
            started += 1
            if started == 3:
                all_started.set()
            try:
                await release.wait()
                return {"ok": True}
            except asyncio.CancelledError:
                cancelled.add(name)
                raise
            finally:
                active -= 1

        model = ReplyModel([call("read", str(index)) for index in range(3)])
        run = asyncio.create_task(ProbeInvestigator(handler)._run([HumanMessage(content="read")], model=model))
        try:
            await asyncio.wait_for(all_started.wait(), timeout=1)
            run.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(run, timeout=1)
            self.assertEqual(active, 0)
            self.assertEqual(cancelled, {"read"})
        finally:
            release.set()
            if not run.done():
                run.cancel()
                await asyncio.gather(run, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
