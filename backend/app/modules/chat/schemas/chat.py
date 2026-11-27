"""Wire-схемы chat и context."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from app.common import LEAD_NAME_MAX_LENGTH
from app.modules.chat.entities import ContextItem, SourceItem, UsageInfo

ATTACHMENT_MAX_FILES = 5
ATTACHMENT_MAX_FILE_BYTES = 5 * 1024 * 1024


class PrechatSubmission(BaseModel):
    """Идентичность посетителя до первого хода (#41)."""

    name: Optional[str] = Field(None, max_length=LEAD_NAME_MAX_LENGTH)
    email: Optional[str] = Field(None, max_length=255)


class ChatRequest(BaseModel):
    """Запрос чата"""

    agent_id: str = Field(..., description="Agent ID")
    message: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="Сообщение пользователя (лимит 1000 символов — защита от OOM)",
    )

    @field_validator("message")
    @classmethod
    def reject_null_byte(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("message must not contain a null byte")
        return value

    locale: Optional[str] = Field(None, description="Язык")
    session_id: Optional[str] = Field(
        None, max_length=200, description="ID сессии (многоходовый диалог)"
    )
    visitor_id: Optional[str] = Field(
        None, max_length=320, description="Идентификатор посетителя"
    )
    timezone: Optional[str] = Field(None, description="Часовой пояс клиента")
    params: Optional[Dict[str, Any]] = Field(
        None, description="Параметры инференса (temperature, max_tokens и т.д.)"
    )
    preview: bool = Field(
        False,
        description="Admin-only Playground turn (#66): keyless agents serve the keyword path",
    )
    context_before: Optional[str] = Field(
        None,
        max_length=4000,
        description="Host-page context inserted before the instruction block (#40)",
    )
    context_after: Optional[str] = Field(
        None,
        max_length=4000,
        description="Host-page context inserted after the retrieval results (#40)",
    )
    prechat: Optional[PrechatSubmission] = Field(
        None, description="Visitor identity captured by the prechat form (#41)"
    )
    attachment_ids: Optional[List[str]] = Field(
        None,
        max_length=ATTACHMENT_MAX_FILES,
        description="Attachment ids from POST /chat/attachments (max 5, #71)",
    )


class ChatResponse(BaseModel):
    """Ответ чата"""

    reply: str = Field(..., description="Ответ AI")
    sources: List[SourceItem] = Field(default_factory=list, description="Источники")
    usage: Optional[UsageInfo] = Field(None, description="Использование токенов")
    session_id: Optional[str] = Field(None, description="ID сессии")
    message_id: Optional[int] = Field(None, description="ID сообщения")
    taken_over: bool = Field(False, description="Сессия перехвачена оператором")
    mode: str = Field("ai", description="ai | human | scripted | rate_limited")
    no_answer_reason: Optional[str] = Field(
        None, description="Why the bot did not answer (contract C3)"
    )
    matched_by: Optional[str] = Field(
        None, description="What matched a scripted reply (keyword)"
    )


class ContextRequest(BaseModel):
    """Запрос retrieval-контекста"""

    agent_id: str = Field(..., description="Agent ID")
    query: str = Field(..., min_length=1, max_length=500, description="Текст запроса")
    top_k: Optional[int] = Field(5, ge=1, le=20, description="Число результатов")
    locale: Optional[str] = Field(None, description="Код языка")


class ContextResponse(BaseModel):
    """Ответ retrieval-контекста"""

    contexts: List[ContextItem] = Field(default_factory=list, description="Результаты retrieval")
