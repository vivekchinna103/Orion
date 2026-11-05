"""Fetch issue status first; use an investigator only for deeper questions."""

import json
import re
from collections.abc import Callable

from langchain_core.language_models import BaseChatModel

from ...errors import AppError
from ...github.client import GitHubClient
from ...logging_config import logger, traced
from ..issue_agent import IssueInvestigator
from ..model import ReasoningTier, create_model_for_role
from .repository_worker import MAX_TASK_CONTEXT_CHARS
from .state import Evidence, TaskFindings, TaskInput


_ISSUE_URL = re.compile(r"https?://github\.com/([^/\s]+)/([^/\s]+)/issues/(\d+)\b", re.I)
_ISSUE_NUMBER = re.compile(r"\bissue\s*(?:#|number\s*)?(\d+)\b", re.I)
_BARE_NUMBER = re.compile(r"(?<![\w/])#(\d+)\b")
_STATUS_ONLY = re.compile(r"\b(?:open|closed|status|state)\b", re.I)
_DEEP = re.compile(r"\b(?:why|how|fix(?:ed|es)?|resolv(?:e|ed)|address(?:ed)?|summari[sz]e|explain|cause|discussion|comment|related|linked|what\s+happened|tell\s+me\s+about)\b", re.I)


def requested_issues(question: str, owner: str, repository: str) -> frozenset[int]:
    numbers = {int(match.group(1)) for match in _ISSUE_NUMBER.finditer(question)}
    numbers.update(int(match.group(1)) for match in _BARE_NUMBER.finditer(question)
                   if not re.search(r"\b(?:PR|pull\s+request)\s*$", question[:match.start()], re.I))
    for match in _ISSUE_URL.finditer(question):
        if match.group(1).casefold() == owner.casefold() and match.group(2).casefold() == repository.casefold():
            numbers.add(int(match.group(3)))
    return frozenset(number for number in numbers if number > 0)


class IssueWorker:
    def __init__(self, *, model_factory: Callable[[ReasoningTier], BaseChatModel] | None = None):
        self._model_factory = model_factory

    @traced("issue_worker.run")
    async def __call__(self, request: TaskInput) -> TaskFindings:
        if request.task.agent != "issue_investigator":
            raise ValueError("Issue worker cannot execute another specialist's task.")
        original = requested_issues(request.question, request.repository.owner, request.repository.repository)
        objective = requested_issues(request.task.objective, request.repository.owner, request.repository.repository)
        numbers = (objective & original) or original
        if not numbers:
            return TaskFindings(summary="No issue number in the selected repository was identified; issue evidence was not fetched.",
                                uncertainties=("Provide an issue number or URL.",))
        if len(numbers) != 1:
            return TaskFindings(summary="Please ask about one issue at a time for this investigation.",
                                uncertainties=("This issue task contained multiple issue numbers.",))
        number = next(iter(numbers))
        status_only = bool(_STATUS_ONLY.search(request.question) and
                           not _DEEP.search(request.task.objective) and
                           not _DEEP.search(request.question))
        async with GitHubClient() as client:
            try:
                issue = await client.get_issue(request.repository, number)
            except AppError as error:
                if error.status_code != 404:
                    raise
                logger.info("issue_worker.reference_not_found", extra={"fields": {"task_id": request.task.id}})
                return TaskFindings(summary=f"GitHub could not find issue #{number} in the selected repository. Please check the issue number.")
            logger.info("issue_worker.status_loaded", extra={"fields": {
                "task_id": request.task.id, "issue_number": number, "state": issue["state"],
                "status_only": status_only,
            }})
            if status_only:
                return TaskFindings(
                    summary=f"Issue #{number} is {issue['state']}.",
                    evidence=(Evidence(reference=issue["url"], description="GitHub issue status"),),
                )
            context = json.dumps({
                "original_question": request.question, "assigned_objective": request.task.objective,
                "issue": issue,
                "prerequisite_evidence": [item.model_dump(mode="json") for item in request.dependency_results],
            }, ensure_ascii=False)
            if len(context) > MAX_TASK_CONTEXT_CHARS:
                raise AppError("The task context exceeds the configured size limit.")
            model = (self._model_factory(request.task.reasoning_tier) if self._model_factory else
                     create_model_for_role("issue_investigator", reasoning_tier=request.task.reasoning_tier))
            try:
                return await IssueInvestigator(
                    request.repository, number, client, model,
                    require_timeline=bool(re.search(r"\b(?:fix(?:ed|es)?|resolv(?:e|ed)|address(?:ed)?|linked|related)\b",
                                                    request.question, re.I)),
                ).investigate(context)
            finally:
                if self._model_factory is None:
                    await model.client.aio.aclose()
                    model.client.close()
