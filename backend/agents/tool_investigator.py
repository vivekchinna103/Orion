"""Shared bounded LangChain read-tool loop for specialist agents."""

import asyncio
import json
import time
from typing import Any

import httpx
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, ValidationError

from ..errors import AppError, ToolBudgetExceeded
from ..logging_config import logger, traced
from ..models import AgentAnswer, ToolCallTrace
from .execution.state import TaskFindings


def findings_tool_schema(result_schema: type[BaseModel] = TaskFindings) -> dict:
    schema = convert_to_openai_tool(result_schema)
    schema["function"]["name"] = "submit_findings"
    schema["function"]["description"] = "Finish with structured findings; call alone, never with read tools."
    return schema


class ToolInvestigator:
    """Specialists provide tools and prompts; this class owns safe execution."""

    _MAX_TOOL_CALLS = 8
    _MAX_PARALLEL_READS = 3
    # Only explicitly approved read tools may overlap. A tool which grants
    # access to another resource must remain an ordering barrier.
    _PARALLEL_READ_TOOLS: frozenset[str] = frozenset()

    def _findings_precondition(
        self, successful_tools: set[str], findings: BaseModel,
    ) -> str | None:
        """Specialists may require specific read evidence before final findings."""
        return None

    async def _run(
        self, messages: list[BaseMessage], *, model=None, structured: bool = False,
        result_schema: type[BaseModel] = TaskFindings,
    ):
        trace: list[ToolCallTrace] = []
        successful_tools: set[str] = set()
        budget_notice_sent = False

        # One extra turn lets the model submit findings after a rejected
        # over-budget read request; it never grants another GitHub read.
        for iteration in range(self._MAX_TOOL_CALLS + 2):
            logger.info("agent.iteration", extra={"fields": {
                "iteration": iteration + 1, "tool_calls_used": len(trace),
            }})
            response = await self._generate(messages, model=model)
            if response.invalid_tool_calls:
                raise AppError("The model returned malformed tool arguments. Please retry.")
            function_calls = response.tool_calls
            logger.info("agent.model_result", extra={"fields": {"requested_tool_calls": len(function_calls)}})
            if structured and any(call["name"] == "submit_findings" for call in function_calls):
                if len(function_calls) != 1 or not function_calls[0].get("id"):
                    raise AppError("The model must submit findings separately from repository reads.")
                try:
                    findings = result_schema.model_validate(function_calls[0]["args"])
                except ValidationError as error:
                    raise AppError("The model returned invalid investigation findings.") from error
                missing = self._findings_precondition(successful_tools, findings)
                if missing:
                    messages.append(response)
                    messages.append(ToolMessage(
                        name="submit_findings", tool_call_id=function_calls[0]["id"],
                        content=json.dumps({"error": missing}), status="error",
                    ))
                    continue
                return findings
            if not function_calls:
                if structured:
                    if budget_notice_sent:
                        raise ToolBudgetExceeded()
                    raise AppError("The model did not submit structured investigation findings.")
                answer = response.text.strip()
                if not answer:
                    raise AppError("The model returned neither text nor a tool call.")
                return AgentAnswer(answer=answer, tool_calls=trace)

            if any(not call.get("id") for call in function_calls):
                raise AppError("The model returned a tool call without an identifier.")
            if len(trace) + len(function_calls) > self._MAX_TOOL_CALLS:
                if budget_notice_sent:
                    raise ToolBudgetExceeded()
                messages.append(response)
                for function_call in function_calls:
                    messages.append(ToolMessage(
                        name=function_call["name"], tool_call_id=function_call["id"],
                        content=json.dumps({
                            "error": "Read budget exhausted. Submit findings from existing evidence only.",
                            "remaining_read_calls": 0,
                        }),
                        status="error",
                    ))
                budget_notice_sent = True
                logger.warning("agent.read_budget_exhausted", extra={"fields": {
                    "read_calls_used": len(trace), "read_call_limit": self._MAX_TOOL_CALLS,
                }})
                continue

            messages.append(response)
            results = await self._execute_read_batch(function_calls)
            for function_call, result in zip(function_calls, results):
                name, arguments = function_call["name"], function_call["args"]
                trace.append(ToolCallTrace(name=name, arguments=arguments))
                if "error" not in result:
                    successful_tools.add(name)
                logger.log(30 if "error" in result else 20, "agent.tool_result", extra={"fields": {
                    "tool": name if name in self._tools else "unknown",
                    "outcome": "error" if "error" in result else "success",
                }})
                messages.append(ToolMessage(
                    name=name, tool_call_id=function_call["id"],
                    content=json.dumps({
                        **result,
                        "remaining_read_calls": self._MAX_TOOL_CALLS - len(trace),
                    }),
                    status="error" if "error" in result else "success",
                ))

        if budget_notice_sent:
            raise ToolBudgetExceeded()
        raise AppError("Agent did not produce a final answer.")

    async def _execute_read_batch(self, function_calls: list[dict]) -> list[dict[str, Any]]:
        """Overlap only admitted, independent reads; return observations in model order."""
        results: list[dict[str, Any]] = []
        parallel_group: list[dict] = []

        async def one(call: dict) -> dict[str, Any]:
            result = await self._execute_tool(call["name"], call["args"])
            if result.get("status_code") == 429:
                # Quota failure is not a repository finding. Stop and cancel
                # sibling requests rather than asking the model to reason on it.
                raise AppError("GitHub API rate limit is exhausted. Try again later.", status_code=429)
            return result

        async def flush() -> None:
            if not parallel_group:
                return
            if len(parallel_group) == 1:
                results.append(await one(parallel_group[0]))
            else:
                semaphore = asyncio.Semaphore(self._MAX_PARALLEL_READS)
                call_durations_ms: list[float] = []

                async def limited(call: dict) -> dict[str, Any]:
                    async with semaphore:
                        started = time.perf_counter()
                        try:
                            return await one(call)
                        finally:
                            call_durations_ms.append((time.perf_counter() - started) * 1000)

                tasks = [asyncio.create_task(limited(call)) for call in parallel_group]
                batch_started = time.perf_counter()
                try:
                    results.extend(await asyncio.gather(*tasks))
                except BaseException:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    raise
                logger.info("agent.read_batch.completed", extra={"fields": {
                    "tool_count": len(parallel_group),
                    "duration_ms": round((time.perf_counter() - batch_started) * 1000, 2),
                    "sum_call_durations_ms": round(sum(call_durations_ms), 2),
                }})
            parallel_group.clear()

        for call in function_calls:
            if call["name"] in self._PARALLEL_READ_TOOLS:
                parallel_group.append(call)
                continue
            await flush()
            results.append(await one(call))
        await flush()
        return results

    async def _execute_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        tool = self._tools.get(name)
        if tool is None:
            return {"error": "Unknown tool. Choose one of the provided read tools."}
        try:
            tool.get_input_schema().model_validate(arguments)
        except ValidationError:
            return {"error": "Invalid arguments. Follow the tool schema."}
        try:
            return await tool.ainvoke(arguments)
        except AppError as error:
            return {"error": error.detail, "status_code": error.status_code}

    @traced("model.generate")
    async def _generate(self, messages: list[BaseMessage], *, model=None) -> AIMessage:
        try:
            active_model = model if model is not None else self._model
            for attempt in range(2):
                try:
                    response = await active_model.ainvoke(messages)
                    break
                except httpx.TransportError:
                    if attempt:
                        raise
                    logger.warning("model.transport_retry", extra={"fields": {"attempt": 1}})
                    await asyncio.sleep(0.5)
        except Exception as error:
            logger.error("model.provider.failed", exc_info=True)
            raise AppError("The model request failed. Check provider configuration and try again.") from error
        if not isinstance(response, AIMessage):
            raise AppError("The model returned an unusable response.")
        usage = response.usage_metadata or {}
        logger.info("analyst.usage", extra={"fields": {
            key: usage[key] for key in ("input_tokens", "output_tokens", "total_tokens")
            if isinstance(usage.get(key), int)
        }})
        return response
