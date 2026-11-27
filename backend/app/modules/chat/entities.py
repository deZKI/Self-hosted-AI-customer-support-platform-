"""Сущности chat (представления ресурсов API)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class ChatAttachmentPayload(BaseModel):
    """Одно вложение, как отдаёт `POST /chat/attachments` (#71).

    Без `text_content`: распарсенный текст — материал prompt, не client payload.
    """

    id: str
    session_id: Optional[str] = None
    message_id: Optional[int] = None
    kind: str = "document"
    filename: str
    mime: Optional[str] = None
    size_bytes: int = 0
    status: str = "uploaded"
    created_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)




class SourceItem(BaseModel):
    """Элемент источника"""

    type: Literal["url", "file"] = Field(..., description="Тип источника")
    title: Optional[str] = Field(None, description="Заголовок")
    url: Optional[str] = Field(None, description="URL (для типа url)")
    snippet: Optional[str] = Field(None, description="Фрагмент сниппета")
    filename: Optional[str] = Field(None, description="Имя файла (для типа file)")




class UsageInfo(BaseModel):
    """Информация об использовании токенов"""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int




class ContextItem(BaseModel):
    """Элемент контекста"""

    type: Literal["url", "file"] = Field(..., description="Тип")
    url: Optional[str] = Field(None, description="URL (для типа url)")
    title: Optional[str] = Field(None, description="Заголовок")
    filename: Optional[str] = Field(None, description="Имя файла (для типа file)")
    score: float = Field(..., ge=0, le=1, description="Оценка схожести")




# ========== Схемы сессий ==========


class SessionListItem(BaseModel):
    """Элемент списка сессий"""

    id: str
    session_id: str
    visitor_id: str | None = None
    visitor_country: str | None = None
    visitor_city: str | None = None
    status: str = "active"
    # #43: кто должен отвечать. `taken_over` ⇒ mode == "human", но один ответ
    # оператора (`mode == "human"`) не трогает `status`.
    mode: str = "ai"
    # #41/#72: identity из prechat, чтобы шапка транскрипта в консоли назвала
    # посетителя без второго запроса. NULL, если форму пропустили.
    contact_name: str | None = None
    contact_email: str | None = None
    human_replied_at: datetime | None = None
    message_count: int = 0
    created_at: datetime
    updated_at: datetime | None = None
    last_message: str | None = None




class MessageFeedbackPayload(BaseModel):
    """Голос как хранится: `rating` на строке сообщения *посетителя*.

    `rating` — `-1 / 0 / +1` на user-ходе, на который отвечал `assistant_message_id`
    (колонка spine `chat_messages.rating`) — голос в контексте транскрипта.
    """

    message_id: int
    assistant_message_id: int
    session_id: str
    rating: int
    cleared: bool = False

