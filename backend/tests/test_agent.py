"""Offline regressions for the LangChain model and manual tool-call boundary."""

import base64
import io
import json
import os
import unittest
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from pydantic import Field

from backend.agents.model import create_model_for_role
from backend.agents.repository_agent import RepositoryAnalyst
from backend.agents.execution.repository_worker import RepositoryWorker
from backend.errors import AppError
from backend.logging_config import logger
from backend.main import app
from backend.models import DirectoryContents, FileContent
from backend.agents.planning_schema import PlanningDecision, PlannedTask
from backend.repository_urls import ParsedRepositoryUrl
from backend.tools.repository import bind_repository_tools


class QueuedChatModel(BaseChatModel):
    """Use real LangChain message conversion without contacting a provider."""

    replies: list[AIMessage] = Field(default_factory=list)
    invocations: list[list[BaseMessage]] = Field(default_factory=list, exclude=True)
    bound_tools: list[Any] = Field(default_factory=list, exclude=True)
    failure_message: str | None = None

    @property
    def _llm_type(self) -> str:
        return "offline-repopilot-test"

    def bind_tools(self, tools, **kwargs):
        self.bound_tools = list(tools)
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.invocations.append(list(messages))
        if self.failure_message is not None:
            raise RuntimeError(self.failure_message)
        if not self.replies:
            raise AssertionError("The agent made an unexpected model call.")
        return ChatResult(generations=[ChatGeneration(message=self.replies.pop(0))])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        return self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def requested_tool(name: str, arguments: dict[str, Any], identifier: str) -> dict:
    return {"name": name, "args": arguments, "id": identifier, "type": "tool_call"}


class AgentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.repository = ParsedRepositoryUrl(owner="example", repository="project")
        self.file = FileContent(
            path="README.md", size_bytes=9, content="# Project", content_status="available"
        )
        self.log_stream = io.StringIO()
        handler = logger.handlers[0]
        previous_stream = handler.setStream(self.log_stream)
        self.addCleanup(handler.setStream, previous_stream)

    async def test_tool_messages_match_ids_and_preserve_signed_assistant_message(self):
        signature = {"call-file": "opaque-provider-signature"}
        assistant = AIMessage(
            content="",
            additional_kwargs={"__gemini_function_call_thought_signatures__": signature},
            tool_calls=[
                requested_tool("get_directory_contents", {}, "call-directory"),
                requested_tool("get_file_content", {"path": "README.md"}, "call-file"),
            ],
        )
        model = QueuedChatModel(
            replies=[assistant, AIMessage(content="README.md describes Project.")]
        )
        with (
            patch(
                "backend.tools.repository.get_directory_contents",
                new_callable=AsyncMock,
                return_value=DirectoryContents(path="", entries=[], is_truncated=False),
            ) as directories,
            patch(
                "backend.tools.repository.get_file_content",
                new_callable=AsyncMock,
                return_value=self.file,
            ) as read_file,
        ):
            agent = RepositoryAnalyst(self.repository, model=model)
            answer = await agent.answer("Explain README.md.")

        self.assertEqual(
            {tool.name for tool in model.bound_tools},
            {"get_repository_metadata", "get_directory_contents", "get_file_content"},
        )
        self.assertTrue(all(isinstance(tool, StructuredTool) for tool in model.bound_tools))
        self.assertEqual(len(model.invocations), 2)
        second_turn = model.invocations[1]
        recorded_assistant = next(message for message in second_turn if isinstance(message, AIMessage))
        self.assertIs(recorded_assistant, assistant)
        self.assertEqual(
            recorded_assistant.additional_kwargs["__gemini_function_call_thought_signatures__"],
            signature,
        )
        results = [message for message in second_turn if isinstance(message, ToolMessage)]
        self.assertEqual([result.tool_call_id for result in results], ["call-directory", "call-file"])
        self.assertEqual(json.loads(results[1].content)["content"], "# Project")
        directories.assert_awaited_once_with(self.repository, "")
        read_file.assert_awaited_once_with(self.repository, "README.md")
        self.assertEqual(answer.answer, "README.md describes Project.")
        self.assertEqual([call.name for call in answer.tool_calls], [
            "get_directory_contents", "get_file_content"
        ])

    async def test_final_content_blocks_return_only_answer_text(self):
        model = QueuedChatModel(replies=[AIMessage(content=[
            {"type": "reasoning", "reasoning": "internal-reasoning-sentinel"},
            {"type": "text", "text": "The entry point is main.py."},
            {"type": "text", "text": "It initializes the application."},
        ])])
        answer = await RepositoryAnalyst(self.repository, model=model).answer("Explain the entry point.")
        self.assertIn("The entry point is main.py.", answer.answer)
        self.assertIn("It initializes the application.", answer.answer)
        self.assertNotIn("internal-reasoning-sentinel", answer.answer)
        self.assertEqual(answer.tool_calls, [])

    async def test_invalid_tool_arguments_and_unknown_tool_become_error_observations(self):
        attempts = [
            requested_tool("get_file_content", {"path": 12}, "non-string"),
            requested_tool("get_file_content", {}, "missing-path"),
            requested_tool("get_file_content", {"path": ""}, "empty-path"),
            requested_tool("get_file_content", {"path": "README.md", "repository": "other"}, "switch-repository"),
            requested_tool("get_repository_metadata", {"owner": "other"}, "switch-owner"),
            requested_tool("unregistered_tool", {}, "unknown-tool"),
        ]
        model = QueuedChatModel(replies=[
            AIMessage(content="", tool_calls=attempts),
            AIMessage(content="The requested tools could not be executed."),
        ])
        with (
            patch("backend.tools.repository.get_file_content", new_callable=AsyncMock) as read_file,
            patch("backend.tools.repository.get_repository_metadata", new_callable=AsyncMock) as metadata,
        ):
            answer = await RepositoryAnalyst(self.repository, model=model).answer("Read the repository.")

        read_file.assert_not_awaited()
        metadata.assert_not_awaited()
        observations = [message for message in model.invocations[1] if isinstance(message, ToolMessage)]
        self.assertEqual(len(observations), len(attempts))
        self.assertEqual([message.tool_call_id for message in observations], [call["id"] for call in attempts])
        for observation in observations:
            self.assertIn("error", json.loads(observation.content))
        self.assertEqual(len(answer.tool_calls), len(attempts))

    async def test_tool_limit_rejects_entire_over_budget_batch_before_execution(self):
        first_batch = [requested_tool("get_file_content", {"path": "README.md"}, f"first-{i}") for i in range(7)]
        second_batch = [requested_tool("get_file_content", {"path": "README.md"}, f"second-{i}") for i in range(2)]
        model = QueuedChatModel(replies=[
            AIMessage(content="", tool_calls=first_batch),
            AIMessage(content="", tool_calls=second_batch),
            AIMessage(content="Inspection was incomplete after seven reads."),
        ])
        with patch(
            "backend.tools.repository.get_file_content", new_callable=AsyncMock, return_value=self.file
        ) as read_file:
            answer = await RepositoryAnalyst(self.repository, model=model).answer("Investigate the repository.")
        self.assertEqual(read_file.await_count, 7)
        self.assertEqual(len(model.invocations), 3)
        self.assertIn("incomplete", answer.answer)
        rejection = [message for message in model.invocations[2] if isinstance(message, ToolMessage)][-1]
        self.assertIn("Read budget exhausted", json.loads(rejection.content)["error"])

    async def test_empty_model_answer_raises_application_error(self):
        model = QueuedChatModel(replies=[AIMessage(content="")])
        with self.assertRaises(AppError) as failure:
            await RepositoryAnalyst(self.repository, model=model).answer("Explain the repository.")
        self.assertEqual(failure.exception.status_code, 502)

    async def test_provider_failure_returns_sanitized_failed_task_and_correlated_logs(self):
        sentinel = "secret-provider-response-sentinel"
        model = QueuedChatModel(failure_message=sentinel)
        stream = io.StringIO()
        handler = logger.handlers[0]
        previous_stream = handler.setStream(stream)
        try:
            with (
                patch("backend.agents.execution.repository_worker.RepositoryWorker",
                      return_value=RepositoryWorker(model_factory=lambda _: model)),
                patch("backend.agents.workflow.PlanningAgent") as router,
            ):
                router.return_value.plan = AsyncMock(return_value=PlanningDecision(
                    outcome="plan", message=None, tasks=[PlannedTask(
                        id="t1", agent="repository_analyst", objective="Explain the repository.",
                        reasoning_tier="medium", depends_on=[],
                    )],
                ))
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client:
                    response = await client.post("/api/v1/agent/ask", json={
                        "repository_url": self.repository.normalized_url,
                        "question": "Explain the repository.",
                    })
        finally:
            handler.setStream(previous_stream)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "failed")
        self.assertEqual(response.json()["execution"]["results"][0]["error"], "worker_failed")
        self.assertNotIn(sentinel, response.text)
        self.assertNotIn(sentinel, stream.getvalue())
        self.assertTrue(response.headers.get("X-Request-ID"))
        records = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertTrue(any(record.get("error_type") == "RuntimeError" for record in records))
        self.assertTrue(all(record["request_id"] == response.headers["X-Request-ID"] for record in records))


class ModelConfigurationTests(unittest.TestCase):
    def test_missing_key_is_a_clear_503_without_loading_local_secrets(self):
        with patch("backend.agents.model.load_dotenv"), patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(AppError) as failure:
                create_model_for_role("repository_analyst")
        self.assertEqual(failure.exception.status_code, 503)
        self.assertIn("GEMINI_API_KEY", failure.exception.detail)

    def test_real_adapter_binds_tools_and_converts_tool_results_to_gemini_user_role(self):
        # Exercise the pinned adapter's request preparation, never model generation.
        repository = ParsedRepositoryUrl(owner="example", repository="project")
        signature = b"opaque-test-signature"
        assistant = AIMessage(
            content="",
            tool_calls=[requested_tool("get_file_content", {"path": "README.md"}, "readme")],
            additional_kwargs={
                "__gemini_function_call_thought_signatures__": {
                    "readme": base64.b64encode(signature).decode("ascii")
                }
            },
        )
        with (
            patch("backend.agents.model.load_dotenv"),
            patch.dict(os.environ, {"GEMINI_API_KEY": "offline-test-key"}, clear=True),
            patch.object(httpx.Client, "send", side_effect=AssertionError("Unexpected network call")),
            patch.object(httpx.AsyncClient, "send", side_effect=AssertionError("Unexpected network call")),
        ):
            model = create_model_for_role("repository_analyst")
            self.addCleanup(model.client.close)
            bound = model.bind_tools(bind_repository_tools(repository))
            request = model._prepare_request([
                SystemMessage(content="Use repository evidence."),
                HumanMessage(content="Explain README.md."),
                assistant,
                ToolMessage(
                    name="get_file_content", tool_call_id="readme",
                    content=json.dumps({"path": "README.md", "content": "# Project"}),
                ),
            ], **bound.kwargs)

        self.assertEqual([content.role for content in request["contents"]], ["user", "model", "user"])
        function_call = request["contents"][1].parts[0]
        self.assertEqual(function_call.function_call.name, "get_file_content")
        self.assertEqual(function_call.thought_signature, signature)
        function_result = request["contents"][2].parts[0].function_response
        self.assertEqual(function_result.name, "get_file_content")
        self.assertEqual(function_result.response["content"], "# Project")
        declarations = [
            declaration.name
            for tool in request["config"].tools
            for declaration in tool.function_declarations
        ]
        self.assertEqual(set(declarations), {
            "get_repository_metadata", "get_directory_contents", "get_file_content"
        })
