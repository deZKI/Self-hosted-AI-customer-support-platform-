"""Wire-схемы macros (request/response)."""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from app.modules.chat.macro_entities import MacroPayload

MACRO_NAME_MAX_LENGTH = 200
MACRO_BODY_MAX_LENGTH = 2500


class MacroCreateRequest(BaseModel):
    """Создать macro; два лимита — контракт API (422 сверх)."""

    name: str = Field(..., min_length=1, max_length=MACRO_NAME_MAX_LENGTH)
    body: str = Field(..., min_length=1, max_length=MACRO_BODY_MAX_LENGTH)

    @field_validator("name", "body")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        text = (value or "").strip()
        if not text:
            raise ValueError("must not be blank")
        return text



class MacroUpdateRequest(BaseModel):
    """Частичное обновление macro; только переданные поля."""

    name: Optional[str] = Field(
        None, min_length=1, max_length=MACRO_NAME_MAX_LENGTH
    )
    body: Optional[str] = Field(
        None, min_length=1, max_length=MACRO_BODY_MAX_LENGTH
    )

    @field_validator("name", "body")
    @classmethod
    def _not_blank(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        text = value.strip()
        if not text:
            raise ValueError("must not be blank")
        return text



class MacroListResponse(BaseModel):
    """`GET /api/v1/admin/macros` — форма для picker консоли."""

    items: List[MacroPayload] = Field(default_factory=list)
    total: int = 0

