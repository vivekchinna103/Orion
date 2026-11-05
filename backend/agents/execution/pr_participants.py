"""Deterministic participant attribution from normalized GitHub PR evidence."""

import asyncio
import re
from collections import Counter
from collections.abc import Awaitable, Callable

from ...errors import AppError
from ...github.client import GitHubClient
from ...github.pr_models import (
    PullRequestComment, PullRequestCommit, PullRequestDetails, PullRequestEvidencePage,
    PullRequestReview,
)
from ...logging_config import logger, traced
from ...repository_urls import ParsedRepositoryUrl
from .state import Evidence, TaskFindings


_MAX_PAGES = 20
_MAX_NAMES_PER_ROLE = 50


def participant_scope(question: str) -> frozenset[str]:
    """Fetch only requested roles; broad 'who worked' questions include all."""
    broad = bool(re.search(r"\b(?:who\s+(?:worked|contributed)|participants|contributors)\b", question, re.I))
    roles = {"opener"}
    if broad or re.search(r"\bcommits?|committ(?:er|ed|ing)s?|authored\b", question, re.I):
        roles.add("commits")
    if broad or re.search(r"\breview(?:s|ers?|ed|ing)?\b", question, re.I):
        roles.add("reviews")
    if broad or re.search(r"\bcomment(?:s|ers?|ed|ing)?\b", question, re.I):
        roles.add("comments")
    return frozenset(roles)


async def _read_pages(
    kind: str, fetch: Callable[[int], Awaitable[PullRequestEvidencePage]],
) -> tuple[list, bool, str | None]:
    items = []
    for page_number in range(1, _MAX_PAGES + 1):
        try:
            page = await fetch(page_number)
        except AppError as error:
            logger.warning("pr_participants.page_failed", extra={"fields": {
                "kind": kind, "page": page_number, "status_code": error.status_code,
            }})
            return items, False, f"{kind} could not be fully checked after page {page_number - 1}."
        items.extend(page.items)
        if page.next_page is None:
            logger.info("pr_participants.category_completed", extra={"fields": {
                "kind": kind, "pages": page_number, "records": len(items),
            }})
            return items, True, None
    logger.warning("pr_participants.page_limit", extra={"fields": {"kind": kind, "page_limit": _MAX_PAGES}})
    return items, False, f"{kind} exceeded the {_MAX_PAGES}-page inspection limit."


def _format_people(people: list[tuple[str | None, str | None]], unit: str) -> tuple[str, bool]:
    counts: Counter[tuple[str, str]] = Counter()
    unknown = 0
    for username, git_name in people:
        if username:
            counts[("login", username)] += 1
        elif git_name:
            counts[("git_name", git_name)] += 1
        else:
            unknown += 1
    entries = sorted(counts.items(), key=lambda item: (-item[1], item[0][1].casefold()))
    shown = entries[:_MAX_NAMES_PER_ROLE]
    labels = [
        f"{'@' if kind == 'login' else ''}{name}"
        f"{' (unlinked Git name)' if kind == 'git_name' else ''}"
        f" ({count} {unit}{'' if count == 1 else 's'})" for (kind, name), count in shown
    ]
    if unknown:
        labels.append(f"Unknown ({unknown})")
    return ", ".join(labels) if labels else "None found", len(entries) > len(shown)


@traced("pr_participants.collect")
async def collect_pr_participants(
    client: GitHubClient, repository: ParsedRepositoryUrl, details: PullRequestDetails,
    *, roles: frozenset[str] = frozenset({"opener", "commits", "reviews", "comments"}),
) -> TaskFindings:
    """Read requested participant categories and preserve incomplete coverage."""
    number = details.number
    streams = {}
    if "commits" in roles:
        streams["commits"] = _read_pages(
            "commits", lambda page: client.list_pull_request_commits(repository, number, page),
        )
    if "reviews" in roles:
        streams["reviews"] = _read_pages(
            "reviews", lambda page: client.list_pull_request_reviews(repository, number, page),
        )
    if "comments" in roles:
        streams["conversation"] = _read_pages(
            "conversation comments", lambda page: client.list_pull_request_comments(repository, number, page),
        )
        streams["review_comments"] = _read_pages(
            "review comments", lambda page: client.list_pull_request_comments(
                repository, number, page, review_comments=True,
            ),
        )
    fetched = dict(zip(streams, await asyncio.gather(*streams.values())))
    commits, commits_complete, commits_warning = fetched.get("commits", ([], True, None))
    reviews, reviews_complete, reviews_warning = fetched.get("reviews", ([], True, None))
    conversation, conversation_complete, conversation_warning = fetched.get("conversation", ([], True, None))
    review_comments, review_comments_complete, review_comments_warning = fetched.get("review_comments", ([], True, None))

    uncertainties = [warning for warning in (
        commits_warning, reviews_warning, conversation_warning, review_comments_warning,
    ) if warning]
    if "commits" in roles and commits_complete and len(commits) != details.commit_count:
        commits_complete = False
        uncertainties.append(
            f"PR metadata reports {details.commit_count} commits, but the commits API returned {len(commits)}."
        )

    author_text, authors_truncated = _format_people([
        (item.author_username, item.author_name) for item in commits
        if isinstance(item, PullRequestCommit)
    ], "commit")
    committer_text, committers_truncated = _format_people([
        (item.committer_username, item.committer_name) for item in commits
        if isinstance(item, PullRequestCommit)
    ], "commit")
    reviewer_text, reviewers_truncated = _format_people([
        (item.username, None) for item in reviews if isinstance(item, PullRequestReview)
    ], "review")
    commenter_text, commenters_truncated = _format_people([
        (item.username, None) for item in [*conversation, *review_comments]
        if isinstance(item, PullRequestComment)
    ], "comment")
    for label, truncated in (
        ("commit authors", authors_truncated), ("committers", committers_truncated),
        ("reviewers", reviewers_truncated), ("commenters", commenters_truncated),
    ):
        if truncated:
            uncertainties.append(f"Only the first {_MAX_NAMES_PER_ROLE} distinct {label} are displayed.")

    def role(text: str, complete: bool) -> str:
        if complete:
            return text
        return f"{text} (partial)" if text != "None found" else "Not fully checked"

    opener = f"@{details.author_username}" if details.author_username else "Unknown (no linked GitHub account)"
    lines = [
        f"PR #{number} participants:",
        f"- PR opener: {opener}",
    ]
    if "commits" in roles:
        lines.extend((
            f"- Commit authors ({len(commits)} {'commit' if len(commits) == 1 else 'commits'} inspected): {role(author_text, commits_complete)}",
            f"- Committers: {role(committer_text, commits_complete)}",
        ))
    if "reviews" in roles:
        lines.append(f"- Reviewers: {role(reviewer_text, reviews_complete)}")
    if "comments" in roles:
        lines.append(f"- Commenters: {role(commenter_text, conversation_complete and review_comments_complete)}")
    evidence = [Evidence(reference=details.url, description="PR opener and requested participant metadata")]
    if "commits" in roles:
        evidence.append(Evidence(reference=f"{details.url}/commits", description="PR commit authors and committers"))
    return TaskFindings(
        summary="\n".join(lines),
        evidence=tuple(evidence),
        uncertainties=tuple(uncertainties),
    )
