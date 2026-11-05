"""Temporary local-only shared-token gate until real user authentication exists."""

import os
import secrets
from uuid import UUID

from fastapi import Header

from .config import load_backend_env
from .errors import AppError


def local_chat_enabled() -> bool:
    load_backend_env()
    return os.getenv("CHAT_LOCAL_MODE", "false").lower() == "true"


def get_local_chat_user_id(
    x_local_chat_token: str | None = Header(default=None),
) -> UUID:
    if not local_chat_enabled():
        raise AppError("Chat history is not enabled.", status_code=503)
    expected = os.getenv("CHAT_LOCAL_TOKEN", "")
    if len(expected) < 32 or expected.startswith("replace-"):
        raise AppError("Local chat access is not configured.", status_code=503)
    if not x_local_chat_token or not secrets.compare_digest(x_local_chat_token, expected):
        raise AppError("Invalid local chat token.", status_code=401)
    try:
        return UUID(os.environ["CHAT_LOCAL_USER_ID"])
    except (KeyError, ValueError) as error:
        raise AppError("Local chat user is not configured.", status_code=503) from error
