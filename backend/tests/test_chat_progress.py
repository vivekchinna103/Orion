import asyncio
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.agents.execution.state import TaskFindings
from backend.agents.planning_schema import PlanningDecision
from backend.agents.workflow import ExecutionWorkflow, RepositoryWorkflow
from backend.chat_progress import latest_run_progress
from backend.chat_api import get_repository_chat_progress
from backend.chat_service import create_chat, send_chat_message
from backend.db import AgentRunProgress, DatabaseBase
from backend.errors import AppError
from backend.models import RoutedAgentAnswer
from backend.repository_urls import ParsedRepositoryUrl


class ProgressWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_conversation_never_announces_an_investigation(self):
        events = []

        async def record(event):
            events.append(event)

        workflow = RepositoryWorkflow(
            ParsedRepositoryUrl("owner", "repo"), progress=record,
        )
        workflow._planner.plan = AsyncMock(return_value=PlanningDecision(
            outcome="conversation", tasks=[], message="I'm doing well, thanks!",
        ))
        result = await workflow.answer("Hi, how are you?")
        self.assertEqual(result.status, "answered")
        self.assertEqual(result.answer, "I'm doing well, thanks!")
        self.assertEqual(
            [(event.stage, event.status) for event in events],
            [("planning", "running"), ("planning", "completed")],
        )

    async def test_parallel_agents_emit_only_the_tasks_actually_dispatched(self):
        events = []

        async def record(event):
            events.append(event)

        async def worker(request):
            await asyncio.sleep(0)
            return TaskFindings(summary=request.task.id)

        plan = PlanningDecision(outcome="plan", message=None, tasks=[
            dict(id="t1", agent="repository_analyst", objective="Inspect repository",
                 reasoning_tier="easy", depends_on=[]),
            dict(id="t2", agent="issue_investigator", objective="Inspect issue",
                 reasoning_tier="medium", depends_on=[]),
        ])
        workflow = ExecutionWorkflow({
            "repository_analyst": worker, "issue_investigator": worker,
        })
        await workflow.run(plan, "Question", ParsedRepositoryUrl("owner", "repo"), progress=record)
        starts = {(event.task_id, event.agent_name) for event in events if event.status == "running"}
        finished = {event.task_id for event in events if event.status == "completed"}
        self.assertEqual(starts, {("t1", "repository_analyst"), ("t2", "issue_investigator")})
        self.assertEqual(finished, {"t1", "t2"})


class ProgressPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(DatabaseBase.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.user_id = uuid4()
        self.repo = ParsedRepositoryUrl("owner", "repo")

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_only_current_running_run_is_visible_and_events_are_safe(self):
        async with self.sessions() as session:
            chat = await create_chat(session, self.user_id, self.repo)
        started = asyncio.Event()
        release = asyncio.Event()

        class Workflow:
            def __init__(self, repository, *, progress):
                self.progress = progress

            async def answer(self, question):
                from backend.chat_progress import ProgressEvent
                await self.progress(ProgressEvent(stage="planning", status="running"))
                started.set()
                await release.wait()
                await self.progress(ProgressEvent(stage="planning", status="completed"))
                return RoutedAgentAnswer(
                    answer="Hello", tool_calls=[],
                    planning=PlanningDecision(outcome="out_of_scope", tasks=[], message="Hello"),
                    status="out_of_scope",
                )

        with patch("backend.chat_service.RepositoryWorkflow", Workflow):
            async with self.sessions() as session:
                task = asyncio.create_task(send_chat_message(
                    session, self.user_id, chat.id, "Hi", progress_sessions=self.sessions,
                ))
                try:
                    await asyncio.wait_for(started.wait(), 3)
                    async with self.sessions() as reader:
                        current = await latest_run_progress(reader, chat.id, after_position=0)
                    self.assertIsNotNone(current)
                    run, events = current
                    self.assertEqual(run.status, "running")
                    self.assertEqual([(event.stage, event.status) for event in events], [
                        ("preparing", "running"), ("preparing", "completed"),
                        ("planning", "running"),
                    ])
                    self.assertTrue(all(event.agent_name is None for event in events))
                    async with self.sessions() as reader:
                        view = await get_repository_chat_progress(
                            chat.id, 0, self.user_id, reader,
                        )
                        self.assertEqual(view.run_id, run.id)
                        self.assertEqual(len(view.events), 3)
                    async with self.sessions() as reader:
                        with self.assertRaises(AppError) as denied:
                            await get_repository_chat_progress(chat.id, 0, uuid4(), reader)
                        self.assertEqual(denied.exception.status_code, 404)
                finally:
                    release.set()
                    await task

        async with self.sessions() as reader:
            self.assertIsNone(await latest_run_progress(reader, chat.id, after_position=0))
            events = (await reader.scalars(select(AgentRunProgress))).all()
        self.assertEqual(events[-1].status, "completed")
