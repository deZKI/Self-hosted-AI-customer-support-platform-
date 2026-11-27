"""Wire-схемы leads (request/response)."""

from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.modules.leads.entities import LeadPayload
from app.common import (
    LEAD_MESSAGE_MAX_LENGTH,
    LEAD_NAME_MAX_LENGTH,
    is_plausible_email,
)



# ========== #41: лиды, email транскрипта, feedback ==========


class LeadSubmitRequest(BaseModel):
    """`POST /api/v1/leads` — offline-форма виджета.

    Правила полей — acceptance-контракт: плохой submit = **field-level** 422
    (`loc == ["body", "<field>"]`), чтобы виджет подсветил поле, а не toast.
    """

    agent_id: str = Field(..., min_length=1, max_length=50)
    session_id: Optional[str] = Field(None, max_length=200)
    name: str = Field(..., min_length=1, max_length=LEAD_NAME_MAX_LENGTH)
    email: str = Field(...)
    message: Optional[str] = Field(None, max_length=LEAD_MESSAGE_MAX_LENGTH)
    page_url: Optional[str] = Field(None, max_length=1000)
    # offline-form (default) | prechat | trigger. `manual` — только оператор.
    source: Literal["offline-form", "prechat", "trigger"] = "offline-form"

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        # max_length задаёт Field; здесь только отсекаем "   " (проходит min_length,
        # но не имя). Пустое имя — field-level 422.
        stripped = (value or "").strip()
        if not stripped:
            raise ValueError("Name cannot be blank")
        return stripped

    @field_validator("message")
    @classmethod
    def _validate_message(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        # `email-validator` не зависимость и не должен появиться на публичном path —
        # проверка stdlib: один `@`, домен с точкой, без пробелов и display-name.
        # Провал — 422 с `loc` на это поле; виджет мапит на свой input.
        cleaned = (value or "").strip()
        if not is_plausible_email(cleaned):
            raise ValueError("Enter a valid email address")
        return cleaned




class LeadListResponse(BaseModel):
    """`GET /api/v1/admin/leads`."""

    items: List[LeadPayload] = Field(default_factory=list)
    total: int = 0
    uncontacted: int = 0




class LeadContactedRequest(BaseModel):
    """Переключатель «связались» в дашборде."""

    contacted: bool




class TranscriptEmailResponse(BaseModel):
    """`POST /api/v1/admin/sessions/{id}/email-transcript`.

    При повторном вызове для той же сессии `sent` — false: условный UPDATE
    делает двойной клик / повтор scheduler no-op с тем же стабильным телом 200.
    """

    success: bool
    sent: bool
    already_sent: bool = False
    recipient: Optional[str] = None
    sent_at: Optional[datetime] = None
    message: Optional[str] = None

