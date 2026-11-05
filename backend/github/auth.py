"""Request-scoped GitHub credentials; credentials are never persisted or logged."""

from contextlib import contextmanager
from contextvars import ContextVar
from collections.abc import Iterator

from ..errors import AppError

_request_github_token: ContextVar[str | None] = ContextVar("request_github_token", default=None)


def normalize_github_token(value: str | None) -> str | None:
    if value is None:
        return None
    token = value.strip()
    if not token:
        return None
    if len(token) > 512 or any(character.isspace() for character in token):
        raise AppError("The GitHub token is not valid.", status_code=422)
    return token


@contextmanager
def use_github_token(value: str | None) -> Iterator[None]:
    """Make one supplied token available only for the current request workflow."""
    token = _request_github_token.set(normalize_github_token(value))
    try:
        yield
    finally:
        _request_github_token.reset(token)


def request_github_token() -> str | None:
    return _request_github_token.get()
