"""Guard PR tool access with explicit identifiers in the original user question."""

import json
import re
from collections.abc import Callable

from langchain_core.language_models import BaseChatModel

from ...errors import AppError
from ...github.client import GitHubClient
from ...logging_config import logger, traced
from ..commit_changes_agent import CommitChangesAnalyst
from ..code_changes_agent import CodeChangesAnalyst
from ..model import ReasoningTier, create_model_for_role
from ..title_intent import is_pr_title_only_request, requested_title_count
from .historical_search import introduction_term, search_added_text
from .pr_participants import collect_pr_participants, participant_scope
from .repository_worker import MAX_TASK_CONTEXT_CHARS
from .state import TaskFindings, TaskInput


_PR_NUMBER = re.compile(r"\b(?:PR|pull[ -]request)\s*(?:#|number\s*)?(\d+)\b", re.IGNORECASE)
_PR_URL = re.compile(r"https?://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)\b", re.IGNORECASE)
_COMMIT_SHA = re.compile(r"\b(?:commit|sha)\s*(?:id\s*)?:?\s*([0-9a-f]{7,64})\b", re.IGNORECASE)
_COMMIT_URL = re.compile(r"https?://github\.com/([^/\s]+)/([^/\s]+)/commit/([0-9a-f]{7,64})\b", re.IGNORECASE)
_PR_PARTICIPANTS = re.compile(
    r"\b(?:who\s+(?:worked|contributed|committed|authored|opened|raised|reviewed|commented)|"
    r"(?:pr|pull\s+request|commit)\s+(?:participants|contributors|authors?|committers?|reviewers?|commenters?)|"
    r"participants|contributors)\b",
    re.IGNORECASE,
)
_OTHER_PR_ANALYSIS = re.compile(
    r"\b(?:summari[sz]e|explain|compare|diff|risk|impact|suggest|rename|title|"
    r"why|how|what\s+changed|which\s+files)\b", re.IGNORECASE,
)
_CODE_ANALYSIS = re.compile(
    r"\b(?:summari[sz]e|explain|review|diff|changes?|impact|risk|files?)\b",
    re.IGNORECASE,
)


def requested_commits(question: str, owner: str, repository: str) -> frozenset[str]:
    shas = {match.group(1).lower() for match in _COMMIT_SHA.finditer(question)}
    for match in _COMMIT_URL.finditer(question):
        if match.group(1).casefold() == owner.casefold() and match.group(2).casefold() == repository.casefold():
            shas.add(match.group(3).lower())
    return frozenset(shas)


def requested_pull_requests(question: str, owner: str, repository: str) -> frozenset[int]:
    """Accept only explicit PR references in the user's question, never invented IDs."""
    numbers = {int(match.group(1)) for match in _PR_NUMBER.finditer(question)}
    for match in _PR_URL.finditer(question):
        if match.group(1).casefold() == owner.casefold() and match.group(2).casefold() == repository.casefold():
            numbers.add(int(match.group(3)))
    return frozenset(number for number in numbers if number > 0)


def build_code_changes_context(
    request: TaskInput, numbers: frozenset[int], shas: frozenset[str] = frozenset(),
    *, title_only: bool = False,
) -> str:
    if request.task.agent != "code_changes_analyst":
        raise ValueError("Code changes worker cannot execute another specialist's task.")
    actual = [item.task_id for item in request.dependency_results]
    if len(actual) != len(set(actual)) or set(actual) != set(request.task.depends_on):
        raise ValueError("Task context must match the declared prerequisites exactly.")
    if any(item.status != "completed" for item in request.dependency_results):
        raise ValueError("Only successful prerequisite results can be used as context.")
    context = json.dumps({
        "original_question": request.question,
        # A planner paraphrase cannot add summary work to a title-only question.
        "assigned_objective": request.question if title_only else request.task.objective,
        "allowed_pr_numbers": sorted(numbers),
        "allowed_commit_shas": sorted(shas),
        "prerequisite_evidence": [item.model_dump(mode="json") for item in request.dependency_results],
    }, ensure_ascii=False)
    if len(context) > MAX_TASK_CONTEXT_CHARS:
        raise AppError("The task context exceeds the configured size limit.")
    return context


class CodeChangesWorker:
    def __init__(self, *, model_factory: Callable[[ReasoningTier], BaseChatModel] | None = None):
        self._model_factory = model_factory

    @traced("code_changes_worker.run")
    async def __call__(self, request: TaskInput) -> TaskFindings:
        requested_numbers = requested_pull_requests(
            request.question, request.repository.owner, request.repository.repository,
        )
        objective_numbers = requested_pull_requests(
            request.task.objective, request.repository.owner, request.repository.repository,
        )
        numbers = (objective_numbers & requested_numbers) or requested_numbers
        requested_shas = requested_commits(
            request.question, request.repository.owner, request.repository.repository,
        )
        objective_shas = requested_commits(
            request.task.objective, request.repository.owner, request.repository.repository,
        )
        shas = (objective_shas & requested_shas) or requested_shas
        title_request = is_pr_title_only_request(request.question)
        context = build_code_changes_context(request, numbers, shas, title_only=title_request)
        logger.info("code_changes_worker.context_prepared", extra={"fields": {
            "task_id": request.task.id, "pr_count": len(numbers), "commit_count": len(shas),
            "dependency_count": len(request.dependency_results),
            "context_chars": len(context), "reasoning_tier": request.task.reasoning_tier,
        }})
        objective_term = introduction_term(request.task.objective)
        original_term = introduction_term(request.question)
        history_term = (objective_term if objective_term and original_term
                        and objective_term.casefold() == original_term.casefold() else
                        original_term if not numbers and not objective_shas else None)
        if history_term:
            logger.info("code_changes_worker.history_search_selected", extra={"fields": {
                "task_id": request.task.id, "term_length": len(history_term),
            }})
            async with GitHubClient() as client:
                return await search_added_text(client, request.repository, history_term)
        if shas and (objective_shas or not numbers):
            async with GitHubClient() as client:
                verified = {}
                for sha in sorted(shas):
                    try:
                        verified[sha] = await client.get_commit_details(request.repository, sha)
                    except AppError as error:
                        if error.status_code != 404:
                            raise
                        logger.info("code_changes_worker.reference_not_found", extra={"fields": {
                            "kind": "commit", "task_id": request.task.id,
                        }})
                        return TaskFindings(summary=(
                            f"GitHub could not find commit {sha} in the selected repository. "
                            "Please provide the correct commit SHA."
                        ))
                logger.info("code_changes_worker.references_verified", extra={"fields": {
                    "kind": "commit", "count": len(verified), "task_id": request.task.id,
                }})
                model = (self._model_factory(request.task.reasoning_tier) if self._model_factory else
                         create_model_for_role("code_changes_analyst", reasoning_tier=request.task.reasoning_tier))
                try:
                    return await CommitChangesAnalyst(
                        request.repository, allowed_shas=shas, model=model, client=client,
                        preloaded_details=verified,
                    ).investigate(context)
                finally:
                    if self._model_factory is None:
                        await model.client.aio.aclose()
                        model.client.close()
        if not numbers:
            return TaskFindings(
                summary="No explicit pull request or commit SHA in the selected repository was identified; change evidence was not fetched.",
                uncertainties=("Provide a PR number, commit SHA, or an explicit bounded text-introduction search.",),
            )
        async with GitHubClient() as client:
            verified = {}
            for number in sorted(numbers):
                try:
                    verified[number] = await client.get_pull_request(request.repository, number)
                except AppError as error:
                    if error.status_code != 404:
                        raise
                    logger.info("code_changes_worker.reference_not_found", extra={"fields": {
                        "kind": "pull_request", "task_id": request.task.id,
                    }})
                    return TaskFindings(summary=(
                        f"GitHub could not find PR #{number} in the selected repository. "
                        "Please provide the correct PR number."
                    ))
            logger.info("code_changes_worker.references_verified", extra={"fields": {
                "kind": "pull_request", "count": len(verified), "task_id": request.task.id,
            }})
            participant_request = bool(_PR_PARTICIPANTS.search(request.question))
            participant_objective = bool(_PR_PARTICIPANTS.search(request.task.objective))
            participant_only = (
                not title_request and not shas
                and not _OTHER_PR_ANALYSIS.search(request.task.objective)
                and (participant_objective or (
                    participant_request and not _OTHER_PR_ANALYSIS.search(request.question)
                ))
            )
            if participant_only:
                logger.info("code_changes_worker.participants_selected", extra={"fields": {
                    "task_id": request.task.id, "pr_count": len(numbers),
                }})
                findings = [await collect_pr_participants(
                    client, request.repository, verified[number],
                    roles=participant_scope(request.question),
                ) for number in sorted(numbers)]
                if len(findings) == 1:
                    return findings[0]
                return TaskFindings(
                    summary="\n\n".join(item.summary for item in findings),
                    evidence=tuple({item.reference: item for finding in findings
                                    for item in finding.evidence}.values()),
                    uncertainties=tuple(note for finding in findings
                                        for note in finding.uncertainties),
                )
            mixed_pr_request = (
                participant_objective and bool(_CODE_ANALYSIS.search(request.task.objective))
                and participant_request and not title_request and not shas
            )
            participants = None
            if mixed_pr_request:
                participants = [await collect_pr_participants(
                    client, request.repository, verified[number],
                    roles=participant_scope(request.question),
                ) for number in sorted(numbers)]
                context_data = json.loads(context)
                context_data["verified_participants"] = [
                    {"summary": item.summary, "uncertainties": item.uncertainties}
                    for item in participants
                ]
                context = json.dumps(context_data, ensure_ascii=False)
                if len(context) > MAX_TASK_CONTEXT_CHARS:
                    raise AppError("The task context exceeds the configured size limit.")
                logger.info("code_changes_worker.mixed_pr_selected", extra={"fields": {
                    "task_id": request.task.id, "pr_count": len(numbers),
                }})
            model = (self._model_factory(request.task.reasoning_tier) if self._model_factory else
                     create_model_for_role("code_changes_analyst", reasoning_tier=request.task.reasoning_tier))
            try:
                analysis = await CodeChangesAnalyst(
                    request.repository, allowed_numbers=numbers, model=model,
                    title_request=title_request,
                    title_count=requested_title_count(request.question) if title_request else 3,
                    participant_request=(participant_request or participant_objective) and not mixed_pr_request,
                    code_summary_only=mixed_pr_request,
                    client=client,
                    preloaded_details=verified,
                ).investigate(context)
                if participants is None:
                    return analysis
                return TaskFindings(
                    summary="\n\n".join([
                        *(item.summary for item in participants),
                        f"Code summary:\n{analysis.summary}",
                    ]),
                    evidence=tuple({item.reference: item for finding in (*participants, analysis)
                                    for item in finding.evidence}.values())[:30],
                    uncertainties=tuple(note for finding in (*participants, analysis)
                                        for note in finding.uncertainties),
                )
            finally:
                if self._model_factory is None:
                    await model.client.aio.aclose()
                    model.client.close()
