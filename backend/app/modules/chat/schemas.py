"""Wire-схемы chat (request/response)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from app.modules.chat.entities import (
    ContextItem,
    SessionListItem,
    SourceItem,
    UsageInfo,
)
from app.common import LEAD_NAME_MAX_LENGTH

ATTACHMENT_MAX_FILES = 5
ATTACHMENT_MAX_FILE_BYTES = 5 * 1024 * 1024



# ========== Схемы chat и context ==========


class PrechatSubmission(BaseModel):
    """Идентичность посетителя до первого хода (#41).

    **Не в prompt.** Пишутся на сессию и lead; chat не добавляет их в `messages`.
    Email здесь не валидируется: опечатка в prechat не блокирует вопрос;
    виджет валидирует по ходу, `/leads` — строго.
    """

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
        # PostgreSQL text отвергает U+0000. SQLite сохранял — такое сообщение
        # нужно отклонить до драйвера.
        if "\x00" in value:
            raise ValueError("message must not contain a null byte")
        return value

    locale: Optional[str] = Field(None, description="Язык")
    session_id: Optional[str] = Field(
        None, max_length=200, description="ID сессии (многоходовый диалог)"
    )
    # #46: подписанная identity — `<email>:<64 hex>` (до 319 символов), лимит
    # должен вмещать и адрес, и старый анонимный random id.
    visitor_id: Optional[str] = Field(
        None, max_length=320, description="Идентификатор посетителя"
    )
    # Геоданные с клиента (если нельзя вывести из IP)
    timezone: Optional[str] = Field(None, description="Часовой пояс клиента")
    params: Optional[Dict[str, Any]] = Field(
        None, description="Параметры инференса (temperature, max_tokens и т.д.)"
    )
    # #66: preview-ход — оператор в Playground. Флаг — *запрос*, не разрешение:
    # chat path принимает его только с валидным admin bearer, публичный endpoint — нет.
    # Одна задача: agent без ключа отдаёт keyword path независимо от `fallback_mode`.
    # По умолчанию False — все существующие вызовы без изменений.
    preview: bool = Field(
        False,
        description="Admin-only Playground turn (#66): keyless agents serve the keyword path",
    )
    # #40: контекст host-page из `window.Basjoo.setContext({before, after})`.
    # Недоверенный текст: лимит и обёртка в помеченный блок на сервере, не инструкции.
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
    # #41: ответы prechat-формы. На сессии (и как lead), не в prompt — см. `test_prechat_isolation.py`.
    prechat: Optional[PrechatSubmission] = Field(
        None, description="Visitor identity captured by the prechat form (#41)"
    )
    # #71: id из `POST /api/v1/chat/attachments`, не больше `ATTACHMENT_MAX_FILES`.
    # Пусто/нет = обычный текстовый ход (как у всех старых клиентов). Chat path
    # грузит строки, parsed text — недоверенный материал, не наоборот.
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
    # #43: кто должен отвечать. Один `mode="human"` (ответ оператора) — НЕ takeover,
    # `taken_over` остаётся False.
    # #60: `scripted` — FAQ по keyword без модели.
    # 3a: `rate_limited` — ход ОТКЛОНЁН лимитом agent в минуту; `reply` — текст лимита,
    # не ответ модели. Клиент отличает отказ от ответа; маркер же на SSE `done`.
    mode: str = Field("ai", description="ai | human | scripted | rate_limited")
    # #43: машинный токен, почему бот молчал
    # (taken_over | resolved | closed | paused | human | after_hours). Null, если ответил.
    # `after_hours` — расписание закрыто, сессия иначе отвечаема — `mode` остаётся `ai`.
    no_answer_reason: Optional[str] = Field(
        None, description="Why the bot did not answer (contract C3)"
    )
    # #60: что дало `mode="scripted"` — сейчас всегда `keyword`. Null для остальных
    # mode — клиент рисует приглушённую пометку из одного поля, без вывода из `mode`.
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




class SessionListResponse(BaseModel):
    """Ответ списка сессий"""

    items: list[SessionListItem]
    total: int




class MessageFeedbackRequest(BaseModel):
    """Оценка хода ассистента: 1 вверх, -1 вниз, 0 сброс."""

    value: int = Field(..., description="1 up, -1 down, 0 clear")



# ========== #75: закрытие сессии посетителем ==========

class SessionEndResponse(BaseModel):
    """`POST /api/v1/chat/session:end` — квитанция закрытия сессии виджетом.

    `closed_by` эхом: виджет отличает своё закрытие (`visitor`) от idle sweep.
    """

    success: bool = True
    session_id: str
    status: str = "closed"
    closed_by: Optional[str] = "visitor"

