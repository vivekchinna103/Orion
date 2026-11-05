"""Recognize PR title requests without confusing them with code renames."""

import re


_TITLE_WORD = re.compile(r"\b(?:titles?|names?)\b", re.IGNORECASE)
_SUGGESTION_CUE = re.compile(
    r"\b(?:suggest(?:ion|ions|ed)?|better|alternatives?|improve|propose|"
    r"recommend(?:ation|ations)?|rename|rewrite|rephrase|new)\b",
    re.IGNORECASE,
)
_NAME_THIS_PR = re.compile(r"\bname\s+(?:this|the)\s+(?:PR|pull request)\b", re.IGNORECASE)
_TITLE_THIS_PR = re.compile(r"\btitle\s+(?:this|the)\s+(?:PR|pull request)\b", re.IGNORECASE)
_ADDITIONAL_OBJECTIVE = re.compile(
    r"\b(?:and|also|plus)\s+(?:(?:also|please)\s+)?"
    r"(?:summari[sz]e|explain|list|count|review|compare|assess|analy[sz]e|"
    r"provide\s+(?:a\s+)?summary|describe\s+(?:the\s+)?changes)\b",
    re.IGNORECASE,
)
_LEADING_OBJECTIVE = re.compile(
    r"\b(?:summari[sz]e|explain|list|count|review|compare|assess|analy[sz]e)\b"
    r"[^.;\n]*\b(?:and|also|plus)\b[^.;\n]*\b(?:titles?|names?)\b",
    re.IGNORECASE,
)
_TITLE_COUNT = re.compile(
    r"\b(one|two|three|four|five|[1-5]|a single|a)\s+"
    r"(?:(?:better|alternative|new|improved)\s+)?"
    r"(?:titles?(?:\s+suggestions?)?|suggestions?\s+for\s+(?:a\s+)?title)\b",
    re.IGNORECASE,
)


def is_pr_title_request(objective: str) -> bool:
    return bool(_NAME_THIS_PR.search(objective) or _TITLE_THIS_PR.search(objective) or (
        _TITLE_WORD.search(objective) and _SUGGESTION_CUE.search(objective)
    ))


def is_pr_title_only_request(text: str) -> bool:
    return bool(is_pr_title_request(text) and not _ADDITIONAL_OBJECTIVE.search(text)
                and not _LEADING_OBJECTIVE.search(text))


def requested_title_count(text: str) -> int:
    """Return the explicitly requested number, or three for an unspecified list."""
    match = _TITLE_COUNT.search(text)
    if not match:
        return 3
    value = match.group(1).casefold()
    return {"a": 1, "a single": 1, "one": 1, "two": 2,
            "three": 3, "four": 4, "five": 5}.get(value, int(value) if value.isdigit() else 3)
