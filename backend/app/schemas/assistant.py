"""AI assistant schemas."""

from datetime import datetime

from typing import Literal

from pydantic import Field, field_validator

from app.schemas.common import CamelModel


class AssistantChatRequest(CamelModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = None
    language: Literal["en", "hi"] = "en"

    @field_validator("message")
    @classmethod
    def clean_message(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Question must contain text.")
        return value.strip()


class AssistantAction(CamelModel):
    path: str
    label: str


class AssistantMessageOut(CamelModel):
    id: int | None = None
    role: str
    content: str
    actions: list[AssistantAction] = Field(default_factory=list)
    created_at: datetime | None = None


class AssistantChatResponse(CamelModel):
    conversation_id: str | None = None
    reply: AssistantMessageOut
    status: str = "APP_ASSISTANT"


class AssistantConversationOut(CamelModel):
    id: str
    title: str
    created_at: datetime | None = None
    messages: list[AssistantMessageOut] = []
