import unittest
import json
from unittest.mock import AsyncMock, Mock

from langchain_core.messages import AIMessage

from backend.agents.context_resolver import ContextResolution, ContextResolver
from backend.chat_context import ChatTurn
from backend.repository_urls import ParsedRepositoryUrl


def _model_decision(decision):
    model = Mock()
    model.with_structured_output.return_value.ainvoke = AsyncMock(return_value={
        "parsed": decision, "raw": AIMessage(content=""), "parsing_error": None,
    })
    return model


class ContextResolverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.repository = ParsedRepositoryUrl(owner="FastAPI", repository="fastapi")
        self.turns = [ChatTurn("Summarize PR #32", "PR #32 changes a database column.")]

    async def test_no_history_requires_no_model_call(self):
        model = _model_decision(None)
        result = await ContextResolver(model=model).resolve("Summarize PR #32", [], self.repository)
        self.assertEqual(result.question, "Summarize PR #32")
        model.with_structured_output.assert_not_called()

    async def test_followup_can_resolve_to_prior_pr(self):
        model = _model_decision(ContextResolution(
            outcome="resolved", question="Which tests did PR #32 add?",
        ))
        result = await ContextResolver(model=model).resolve(
            "Which tests did it add?", self.turns, self.repository,
        )
        self.assertEqual(result.question, "Which tests did PR #32 add?")

    async def test_older_compacted_subject_can_resolve_followup(self):
        model = _model_decision(ContextResolution(
            outcome="resolved", question="Which tests did PR #12 add?",
        ))
        result = await ContextResolver(model=model).resolve(
            "Which tests did that earlier PR add?",
            [ChatTurn("Summarize PR #47", "PR #47 updates docs.")],
            self.repository,
            summary="Earlier conversation discussed PR #12 and its tests.",
        )
        self.assertEqual(result.question, "Which tests did PR #12 add?")

    async def test_budget_drops_oldest_turns_before_the_model_call(self):
        model = _model_decision(ContextResolution(
            outcome="resolved", question="What about PR #20?",
        ))
        model.get_num_tokens_from_messages.return_value = 9000
        turns = [ChatTurn(
            f"Discuss PR #{number} " + "x" * 1500,
            "Prior answer " + "y" * 3000,
        ) for number in range(1, 21)]
        result = await ContextResolver(model=model).resolve(
            "What about it?", turns, self.repository,
        )
        self.assertEqual(result.question, "What about PR #20?")
        sent = model.with_structured_output.return_value.ainvoke.await_args.args[0]
        questions = [turn["question"] for turn in json.loads(sent[1].content)["recent_turns"]]
        self.assertFalse(any(question.startswith("Discuss PR #1 ") for question in questions))
        self.assertTrue(any(question.startswith("Discuss PR #20 ") for question in questions))

    async def test_ambiguous_reference_clarifies(self):
        turns = [ChatTurn("Compare PR #32 and PR #33", "Both change authentication.")]
        model = _model_decision(ContextResolution(
            outcome="clarify", message="Do you mean PR #32 or PR #33?",
        ))
        result = await ContextResolver(model=model).resolve("Did it fix the bug?", turns, self.repository)
        self.assertEqual(result.outcome, "clarify")

    async def test_invented_reference_is_rejected(self):
        model = _model_decision(ContextResolution(
            outcome="resolved", question="Which tests did PR #99 add?",
        ))
        result = await ContextResolver(model=model).resolve(
            "Which tests did it add?", self.turns, self.repository,
        )
        self.assertEqual(result.outcome, "clarify")

    async def test_other_repository_url_is_rejected(self):
        model = _model_decision(ContextResolution(
            outcome="resolved", question="Summarize https://github.com/Other/repo/pull/32",
        ))
        result = await ContextResolver(model=model).resolve(
            "Summarize it", self.turns, self.repository,
        )
        self.assertEqual(result.outcome, "clarify")

    async def test_dropping_explicit_pr_reference_is_rejected(self):
        model = _model_decision(ContextResolution(
            outcome="resolved", question="Compare the tests added by PR #32.",
        ))
        result = await ContextResolver(model=model).resolve(
            "Compare PR #32 with PR #47 and their tests.", self.turns,
            self.repository,
        )
        self.assertEqual(result.outcome, "clarify")

    async def test_self_contained_question_must_not_be_rewritten(self):
        model = _model_decision(None)
        result = await ContextResolver(model=model).resolve(
            "Summarize PR #47.", self.turns, self.repository,
        )
        self.assertEqual(result.question, "Summarize PR #47.")
        model.with_structured_output.assert_not_called()
