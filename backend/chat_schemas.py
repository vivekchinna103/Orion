"""Public chat-history API schemas; operational graph state is not exposed."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .models import RoutedAgentAnswer


class CreateChatRequest(BaseModel):
    repository_url: str = Field(max_length=200)


class ChatSummary(BaseModel):
    id: UUID
    repository_url: str
    title: str | None
    is_pinned: bool = False
    created_at: datetime
    expires_at: datetime


class UpdateChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    is_pinned: bool | None = None
    title: str | None = Field(default=None, min_length=1, max_length=160)

    @model_validator(mode="after")
    def require_changes(self):
        if not self.model_fields_set:
            raise ValueError("Provide a title or pin state to update.")
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("Chat title and pin state cannot be null.")
        return self


class ChatList(BaseModel):
    chats: list[ChatSummary]
    next_cursor: str | None


class ChatMessageView(BaseModel):
    id: UUID
    position: int
    role: str
    content: str
    created_at: datetime
    feedback_rating: Literal[-1, 1] | None = None


class SaveMessageFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rating: Literal[-1, 1]

    @field_validator("rating", mode="before")
    @classmethod
    def require_integer_rating(cls, value):
        if type(value) is not int:
            raise ValueError("Rating must be the integer 1 or -1.")
        return value


class MessageFeedbackView(BaseModel):
    assistant_message_id: UUID
    rating: Literal[-1, 1]
    created_at: datetime
    updated_at: datetime


class ChatMessageList(BaseModel):
    messages: list[ChatMessageView]
    next_cursor: int | None


class SendChatMessageRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4_000)


class SendChatMessageResponse(BaseModel):
    user_message: ChatMessageView
    assistant_message: ChatMessageView
    result: RoutedAgentAnswer


class RunProgressEventView(BaseModel):
    id: int
    stage: str
    status: str
    task_id: str | None
    agent_name: str | None
    created_at: datetime


class RunProgressView(BaseModel):
    run_id: UUID
    status: str
    events: list[RunProgressEventView]
