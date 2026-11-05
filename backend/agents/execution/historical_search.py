"""Bounded, deterministic search for text added in recent default-branch commits."""

import asyncio
import re
from dataclasses import dataclass
from time import monotonic

from ...errors import AppError
from ...github.client import GitHubClient
from ...logging_config import logger, traced
from ...repository_urls import ParsedRepositoryUrl
from ...tools.commits import get_changed_files_page, list_recent_commits
from .state import Evidence, TaskFindings

MAX_COMMITS = 50
MAX_SECONDS = 10.0
CONCURRENCY = 4
_INTRODUCTION = re.compile(
    r"\b(?:first\s+(?:(?:commit\s+that\s+)?(?:introduced|added))|introduced\s+first)\b", re.I,
)
_QUOTED = re.compile(r"`([^`\r\n]{1,80})`|'([^'\r\n]{1,80})'|\"([^\"\r\n]{1,80})\"")
_UNQUOTED = re.compile(
    r"\bfirst\s+(?:commit\s+that\s+)?(?:introduced|added)\s+"
    r"(?:the\s+word\s+)?([A-Za-z_][\w.-]{0,79})\b", re.I,
)
_NOT_TERMS = {"anywhere", "in", "into", "the", "this", "that", "a", "an"}


def introduction_term(question: str) -> str | None:
    """Only explicit historical-text searches enter this read-heavy path."""
    if not _INTRODUCTION.search(question) or not re.search(r"\bcommit\b", question, re.I):
        return None
    match = _QUOTED.search(question)
    if match:
        return next((part for part in match.groups() if part), None)
    match = _UNQUOTED.search(question)
    return match.group(1) if match and match.group(1).lower() not in _NOT_TERMS else None


@dataclass(frozen=True)
class CommitInspection:
    sha: str
    url: str
    files_seen: int
    patches_seen: int
    complete: bool
    matches: tuple[tuple[str, str], ...]
    error_status: int | None = None


async def _inspect_commit(
    client: GitHubClient, repository: ParsedRepositoryUrl, commit: dict[str, str], term: str
) -> CommitInspection:
    matches: list[tuple[str, str]] = []
    files_seen = patches_seen = 0
    complete = True
    try:
        for page in range(1, 31):
            files, maybe_more = await get_changed_files_page(client, repository, commit["sha"], page)
            for file in files:
                files_seen += 1
                patch = file["patch"]
                if patch is None:
                    complete = False
                    continue
                patches_seen += 1
                for line in patch.splitlines():
                    if line.startswith("+") and not line.startswith("+++") and term.casefold() in line[1:].casefold():
                        if len(matches) < 5:
                            match_at = line.casefold().find(term.casefold(), 1)
                            excerpt_start = max(1, match_at - 40)
                            matches.append((file["path"], line[excerpt_start:excerpt_start + 120]))
                        break
            if not maybe_more:
                break
            if page == 30:
                complete = False
    except AppError as error:
        logger.warning("history.commit_read_failed", extra={"fields": {
            "files_seen": files_seen, "status_code": error.status_code,
        }})
        return CommitInspection(commit["sha"], commit["url"], files_seen, patches_seen,
                                False, tuple(matches), error_status=error.status_code)
    return CommitInspection(commit["sha"], commit["url"], files_seen, patches_seen,
                            complete, tuple(matches))


@traced("history.search_added_text")
async def search_added_text(
    client: GitHubClient, repository: ParsedRepositoryUrl, term: str
) -> TaskFindings:
    deadline = monotonic() + MAX_SECONDS
    try:
        async with asyncio.timeout_at(deadline):
            metadata = await client.get_repository_metadata(repository)
            # One extra metadata item tells us whether history continues past our cap.
            commits = await list_recent_commits(client, repository, metadata.default_branch,
                                                MAX_COMMITS + 1)
    except AppError as error:
        logger.warning("history.search_setup_failed", extra={"fields": {"reason": type(error).__name__}})
        return TaskFindings(
            summary="I could not start the bounded commit-history search.",
            uncertainties=(("GitHub's API rate limit was reached." if error.status_code == 429 else
                            "GitHub repository metadata or commit history was unavailable."),),
        )
    except TimeoutError:
        logger.warning("history.search_setup_failed", extra={"fields": {"reason": "timeout"}})
        return TaskFindings(
            summary="I could not start the bounded commit-history search.",
            uncertainties=("GitHub repository metadata or commit history did not load within 10 seconds.",),
        )

    selected = commits[:MAX_COMMITS]
    inspected: list[CommitInspection] = []
    timed_out = False
    rate_limited = False
    for start in range(0, len(selected), CONCURRENCY):
        remaining = deadline - monotonic()
        if remaining <= 0:
            timed_out = True
            break
        tasks = [asyncio.create_task(_inspect_commit(client, repository, item, term))
                 for item in selected[start:start + CONCURRENCY]]
        done, pending = await asyncio.wait(tasks, timeout=remaining)
        inspected.extend(task.result() for task in done)
        if pending:
            timed_out = True
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            break
        logger.info("history.search_progress", extra={"fields": {
            "commits_inspected": len(inspected), "commit_limit": MAX_COMMITS,
        }})
        if any(item.error_status == 429 for item in inspected):
            rate_limited = True
            break

    order = {item["sha"]: position for position, item in enumerate(selected)}
    candidates = sorted((item for item in inspected if item.matches),
                        key=lambda item: order[item.sha], reverse=True)
    fully_inspected = sum(item.complete for item in inspected)
    incomplete = len(inspected) - fully_inspected
    history_exhausted = len(commits) < MAX_COMMITS + 1 and len(inspected) == len(selected)
    definitive = history_exhausted and incomplete == 0 and not timed_out
    scope = f"default-branch history ({metadata.default_branch})"
    if candidates:
        chosen = candidates[0]
        path, _ = chosen.matches[0]
        qualifier = "first verified addition" if definitive else "oldest matching addition found in this bounded search"
        summary = (f"Commit {chosen.sha} is the {qualifier} of {term!r} in {scope}; "
                   f"it added a matching line in {path}. Checked {len(inspected)} commit diffs "
                   f"({fully_inspected} completely inspected).")
    else:
        summary = (f"No added occurrence of {term!r} was found in {len(inspected)} checked commit diffs "
                   f"on {scope} ({fully_inspected} completely inspected).")
    evidence = tuple(Evidence(
        reference=item.url,
        description=f"Added {term!r} in {item.matches[0][0]}: {item.matches[0][1][:120]}",
    ) for item in candidates[:5])
    caveats = []
    if not definitive:
        caveats.append("This does not establish the first occurrence anywhere in repository history.")
    if len(commits) > MAX_COMMITS:
        caveats.append(f"Search capped at the {MAX_COMMITS} most recent default-branch commits.")
    if timed_out:
        caveats.append(f"Search stopped at the {MAX_SECONDS:g}-second time limit.")
    if rate_limited:
        caveats.append("Search stopped because GitHub's API rate limit was reached.")
    if incomplete:
        caveats.append(f"{incomplete} inspected commits had missing, unreadable, or partial patches.")
    caveats.append("Other branches were not searched.")
    return TaskFindings(summary=summary, evidence=evidence, uncertainties=tuple(caveats))
