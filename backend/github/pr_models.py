"""Normalized, read-only evidence returned by GitHub pull-request tools."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class PullRequestDetails(BaseModel):
    number: int
    title: str
    body: str | None
    body_truncated: bool = False
    state: str
    draft: bool
    merged: bool
    merged_at: datetime | None
    author_username: str | None
    base_ref: str
    base_sha: str
    head_ref: str
    head_sha: str
    commit_count: int
    changed_file_count: int
    additions: int
    deletions: int
    url: str


class PullRequestCommit(BaseModel):
    sha: str
    url: str
    author_username: str | None
    author_name: str | None
    committer_username: str | None
    authored_at: datetime | None
    message: str
    message_truncated: bool
    committer_name: str | None = None


class PullRequestFile(BaseModel):
    path: str
    previous_path: str | None
    status: str
    additions: int
    deletions: int
    changes: int
    blob_sha: str
    url: str
    patch_available: bool


class PullRequestFilePatch(BaseModel):
    path: str
    page: int
    patch: str | None
    patch_status: Literal["available", "unavailable", "too_large"]
    url: str


class PullRequestReview(BaseModel):
    username: str | None
    state: str
    submitted_at: datetime | None
    url: str


class PullRequestComment(BaseModel):
    username: str | None
    body: str
    body_truncated: bool
    created_at: datetime
    url: str
    path: str | None = None


class PullRequestEvidencePage(BaseModel):
    pull_request_number: int
    kind: Literal["commits", "files", "reviews", "conversation_comments", "review_comments"]
    page: int
    per_page: int
    next_page: int | None
    provider_limit_reached: bool = False
    items: list[PullRequestCommit | PullRequestFile | PullRequestReview | PullRequestComment]
