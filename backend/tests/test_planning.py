"""Offline contract tests; these do not establish live intent accuracy."""

import io
import json
import os
import unittest
from copy import deepcopy
from unittest.mock import AsyncMock, Mock, patch

import httpx
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import ValidationError

from backend.agents.model import create_model_for_role
from backend.agents.planning_agent import PlanningAgent
from backend.agents.planning_schema import PlanningDecision
from backend.agents.workflow import RepositoryWorkflow
from backend.agents.execution.state import ExecutionReport, TaskFindings, TaskResult
from backend.errors import AppError
from backend.logging_config import logger
from backend.main import app
from backend.repository_urls import ParsedRepositoryUrl


def task(identifier="t1", agent="repository_analyst", dependencies=None):
    return dict(id=identifier, agent=agent, objective="Explain the requested source",
                reasoning_tier="medium", depends_on=dependencies or [])


def plan(*tasks):
    return dict(outcome="plan", tasks=list(tasks or [task()]), message=None)


def planner_model(result):
    model = Mock()
    model.with_structured_output.return_value.ainvoke = AsyncMock(return_value={
        "raw": AIMessage(content="private-model-content", usage_metadata={
            "input_tokens": 100, "output_tokens": 50, "total_tokens": 150,
        }), "parsed": result, "parsing_error": None,
    })
    return model


class PlanValidationTests(unittest.TestCase):
    def test_single_parallel_sequential_and_mixed_plans(self):
        cases = [plan(), plan(task(), task("t2")),
                 plan(task(), task("t2", dependencies=["t1"])),
                 plan(task(), task("t2"), task("t3", dependencies=["t1", "t2"]))]
        for value in cases:
            with self.subTest(value=value):
                self.assertEqual(PlanningDecision.model_validate(value).outcome, "plan")

    def test_forward_dependencies_are_valid_list_order_is_not_execution_order(self):
        PlanningDecision.model_validate(plan(task(dependencies=["t2"]), task("t2")))

    def test_invalid_graphs_are_rejected(self):
        invalid = [
            plan(task(), task()),
            plan(task(dependencies=["t1"])),
            plan(task(dependencies=["t2"])),
            plan(task(dependencies=["t2"]), task("t2", dependencies=["t1"])),
            plan(task(), task("t2", dependencies=["t1", "t1"])),
            plan(task(), task("t2", dependencies=["t3"]), task("t3", dependencies=["t2"])),
        ]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                PlanningDecision.model_validate(value)

    def test_unknown_roles_tiers_fields_and_blank_objectives_are_rejected(self):
        for field, value in [("agent", "execute_shell"), ("reasoning_tier", "extreme"),
                             ("objective", "   "), ("model", "user-chosen-model"),
                             ("id", "arbitrary"), ("objective", "x" * 321)]:
            payload = plan()
            payload["tasks"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                PlanningDecision.model_validate(payload)
        with self.assertRaises(ValidationError):
            PlanningDecision.model_validate({**plan(), "repository_url": "https://other/repo"})

    def test_task_limit_and_outcome_invariants(self):
        six = plan(*(task(f"t{i}") for i in range(1, 7)))
        PlanningDecision.model_validate(six)
        invalid = [dict(outcome="plan", tasks=[], message=None),
                   {**plan(), "message": "unnecessary narrative"},
                   {**deepcopy(six), "tasks": six["tasks"] + [task()]},
                   dict(outcome="clarify", tasks=[], message=" "),
                   dict(outcome="out_of_scope", tasks=[], message=None),
                   {**plan(), "outcome": "clarify", "message": "Which PR?"}]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                PlanningDecision.model_validate(value)
        for outcome in ("conversation", "clarify", "out_of_scope"):
            PlanningDecision.model_validate(dict(outcome=outcome, tasks=[], message="A message"))


class PlanningTests(unittest.IsolatedAsyncioTestCase):
    async def test_greeting_cannot_hide_a_repository_request(self):
        conversation = dict(outcome="conversation", tasks=[], message="Hello! What would you like to know?")
        repository_plan = plan(task())
        model = planner_model(conversation)
        model.with_structured_output.return_value.ainvoke = AsyncMock(side_effect=[
            {"raw": AIMessage(content=""), "parsed": conversation, "parsing_error": None},
            {"raw": AIMessage(content=""), "parsed": repository_plan, "parsing_error": None},
        ])

        decision = await PlanningAgent(model=model).plan(
            "Hi, can you tell me about who authored this repository?"
        )

        self.assertEqual(decision.outcome, "plan")
        self.assertEqual(model.with_structured_output.return_value.ainvoke.await_count, 2)

    async def test_transport_failure_is_retried_once(self):
        model = planner_model(plan())
        structured = model.with_structured_output.return_value
        valid = await structured.ainvoke([HumanMessage(content="offline")])
        structured.ainvoke = AsyncMock(side_effect=[httpx.ConnectError("temporary disconnect"), valid])
        decision = await PlanningAgent(model=model).plan("Explain the repository")
        self.assertEqual(decision.outcome, "plan")
        self.assertEqual(structured.ainvoke.await_count, 2)

    def setUp(self):
        self.repository = ParsedRepositoryUrl("owner", "project")
        self.stream = io.StringIO()
        handler = logger.handlers[0]
        previous = handler.setStream(self.stream)
        self.addCleanup(handler.setStream, previous)

    async def test_planner_is_tool_free_and_logs_only_usage_and_outcome(self):
        model = planner_model(plan())
        query = "private-question-sentinel"
        result = await PlanningAgent(model=model).plan(query)
        model.with_structured_output.assert_called_once_with(
            PlanningDecision, method="json_schema", include_raw=True)
        messages = model.with_structured_output.return_value.ainvoke.await_args.args[0]
        self.assertIsInstance(messages[0], SystemMessage)
        self.assertIsInstance(messages[1], HumanMessage)
        self.assertEqual(messages[1].content, query)
        model.bind_tools.assert_not_called()
        self.assertEqual(result.outcome, "plan")
        logs = self.stream.getvalue()
        self.assertNotIn(query, logs)
        self.assertNotIn("private-model-content", logs)
        self.assertIn('"total_tokens": 150', logs)
        self.assertIn("planner.validated", logs)

    async def test_invalid_output_never_executes_a_specialist(self):
        for payload in [plan(task(dependencies=["t2"])), plan(task(agent="execute_shell"))]:
            executor = Mock(run=AsyncMock())
            with self.assertRaises(AppError) as raised:
                await RepositoryWorkflow(self.repository, router_model=planner_model(payload), executor=executor).answer("Question")
            executor.run.assert_not_awaited()
            self.assertEqual(raised.exception.status_code, 502)

    async def test_truncated_or_unparseable_output_fails_without_retry(self):
        model = planner_model(None)
        model.with_structured_output.return_value.ainvoke.return_value["parsing_error"] = ValueError("secret")
        with self.assertRaises(AppError):
            await PlanningAgent(model=model).plan("Question")
        self.assertEqual(model.with_structured_output.return_value.ainvoke.await_count, 1)
        self.assertNotIn("secret", self.stream.getvalue())

    async def test_single_repository_plan_preserves_original_question(self):
        question = "Explain routing.py and its error handling"
        executor = Mock(run=AsyncMock(return_value=ExecutionReport(results=(
            TaskResult(task_id="t1", status="completed", findings=TaskFindings(summary="Explanation")),
        ))))
        result = await RepositoryWorkflow(self.repository, router_model=planner_model(plan()), executor=executor).answer(question)
        self.assertEqual(executor.run.await_args.args[1:], (question, self.repository))
        self.assertEqual(result.status, "answered")
        self.assertEqual(result.execution.results[0].findings.summary, "Explanation")

    async def test_multitask_plan_runs_and_reports_unavailable_specialists(self):
        payload = plan(task(), task("t2", "code_changes_analyst"),
                       task("t3", "code_changes_analyst", ["t1", "t2"]))
        executor = Mock(run=AsyncMock(return_value=ExecutionReport(results=(
            TaskResult(task_id="t1", status="completed", findings=TaskFindings(summary="Repository findings")),
            TaskResult(task_id="t2", status="failed", error="worker_unavailable"),
            TaskResult(task_id="t3", status="blocked", error="dependency_failed"),
        ))))
        result = await RepositoryWorkflow(self.repository, router_model=planner_model(payload), executor=executor).answer("Question")
        executor.run.assert_awaited_once()
        self.assertEqual(result.status, "partially_answered")
        self.assertEqual(result.planning.model_dump(), payload)
        self.assertIn("Unanswered parts", result.answer)
        self.assertEqual(result.tool_calls, [])

    async def test_unavailable_and_nonplan_outcomes_do_not_execute(self):
        cases = [(plan(task(agent=agent)), "not_available") for agent in (
            "code_changes_analyst", "issue_investigator", "implementation_planner")]
        cases += [(dict(outcome="conversation", tasks=[], message="Glad to hear it!"), "answered"),
                  (dict(outcome="clarify", tasks=[], message="Which PR?"), "clarification_required"),
                  (dict(outcome="out_of_scope", tasks=[], message="Writes unavailable"), "out_of_scope")]
        for payload, expected in cases:
            with self.subTest(payload=payload):
                executor = Mock(run=AsyncMock(return_value=ExecutionReport(results=(
                    TaskResult(task_id="t1", status="failed", error="worker_unavailable"),
                ))))
                result = await RepositoryWorkflow(self.repository, router_model=planner_model(payload), executor=executor).answer("Question")
                if payload["outcome"] == "plan":
                    executor.run.assert_awaited_once()
                else:
                    executor.run.assert_not_awaited()
                self.assertEqual(result.status, expected)

    async def test_plan_endpoint_never_executes_and_ask_exposes_plan(self):
        payload = plan(task(), task("t2", "code_changes_analyst"))
        model = planner_model(payload)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            with patch("backend.agents.planning_agent.create_model_for_role", return_value=model), \
                 patch("backend.agents.workflow.ExecutionWorkflow") as executor:
                executor.return_value.run = AsyncMock(return_value=ExecutionReport(results=(
                    TaskResult(task_id="t1", status="failed", error="worker_unavailable"),
                    TaskResult(task_id="t2", status="failed", error="worker_unavailable"),
                )))
                body = dict(repository_url=self.repository.normalized_url, question="Question")
                response = await client.post("/api/v1/agent/plan", json=body)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), payload)
                executor.assert_not_called()
                response = await client.post("/api/v1/agent/ask", json=body)
                self.assertEqual(response.json()["planning"], payload)
                self.assertEqual(response.json()["status"], "not_available")
                executor.return_value.run.assert_awaited_once()
                response = await client.post("/api/v1/agent/plan", json={**body, "repository_url": "invalid"})
                self.assertEqual(response.status_code, 422)
                model.with_structured_output.return_value.ainvoke.side_effect = RuntimeError("secret-sentinel")
                response = await client.post("/api/v1/agent/plan", json=body)
                self.assertEqual(response.status_code, 502)
                self.assertNotIn("secret-sentinel", response.text)
        self.assertNotIn("secret-sentinel", self.stream.getvalue())


class ModelPolicyTests(unittest.TestCase):
    def test_role_specific_models_and_low_planner_thinking(self):
        with patch("backend.agents.model.load_dotenv"), patch.dict(os.environ, {
            "GEMINI_API_KEY": "offline-key", "GEMINI_ROUTER_MODEL": "router-test",
            "GEMINI_REPOSITORY_MODEL": "analyst-test",
        }, clear=True), patch("backend.agents.model.ChatGoogleGenerativeAI") as constructor:
            create_model_for_role("router")
            create_model_for_role("repository_analyst")
            first, second = constructor.call_args_list
            self.assertEqual(first.kwargs["model"], "router-test")
            self.assertEqual(first.kwargs["thinking_level"], "low")
            self.assertEqual(first.kwargs["max_output_tokens"], 2048)
            self.assertLess(first.kwargs["max_output_tokens"], second.kwargs["max_output_tokens"])

    def test_context_resolver_uses_small_low_thinking_model(self):
        with patch("backend.agents.model.load_dotenv"), patch.dict(os.environ, {
            "GEMINI_API_KEY": "offline-key", "GEMINI_ROUTER_MODEL": "router-test",
        }, clear=True), patch("backend.agents.model.ChatGoogleGenerativeAI") as constructor:
            create_model_for_role("context_resolver")
            self.assertEqual(constructor.call_args.kwargs["model"], "router-test")
            self.assertEqual(constructor.call_args.kwargs["thinking_level"], "low")
            self.assertEqual(constructor.call_args.kwargs["max_output_tokens"], 768)

    def test_existing_analyst_setting_and_invalid_role(self):
        with patch("backend.agents.model.load_dotenv"), patch.dict(os.environ, {
            "GEMINI_API_KEY": "offline-key", "GEMINI_MODEL": "existing-model",
        }, clear=True), patch("backend.agents.model.ChatGoogleGenerativeAI") as constructor:
            create_model_for_role("repository_analyst")
            self.assertEqual(constructor.call_args.kwargs["model"], "existing-model")
            with self.assertRaises(ValueError):
                create_model_for_role("unknown")

    def test_real_adapter_prepares_schema_and_low_thinking_offline(self):
        with patch("backend.agents.model.load_dotenv"), patch.dict(os.environ, {
            "GEMINI_API_KEY": "offline-key",
        }, clear=True), patch.object(httpx.Client, "send", side_effect=AssertionError("Network forbidden")), \
             patch.object(httpx.AsyncClient, "send", side_effect=AssertionError("Network forbidden")):
            model = create_model_for_role("router")
            self.addCleanup(model.client.close)
            prepared = []

            def fake_generate(instance, messages, stop=None, run_manager=None, **kwargs):
                prepared.append(instance._prepare_request(messages, stop=stop, **kwargs))
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content=json.dumps(plan())))])

            with patch.object(type(model), "_generate", autospec=True, side_effect=fake_generate):
                result = model.with_structured_output(
                    PlanningDecision, method="json_schema", include_raw=True,
                ).invoke([HumanMessage(content="Explain architecture")])
            self.assertEqual(result["parsed"].outcome, "plan")
            self.assertEqual(prepared[0]["config"].response_mime_type, "application/json")
            self.assertIsNotNone(prepared[0]["config"].response_json_schema)
            self.assertEqual(prepared[0]["config"].thinking_config.thinking_level.value.lower(), "low")
