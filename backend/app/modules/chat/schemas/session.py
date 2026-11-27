"""Wire-схемы сессий."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel

from app.modules.chat.entities import SessionListItem


class SessionListResponse(BaseModel):
    """Ответ списка сессий"""

    items: list[SessionListItem]
    total: int


class SessionEndResponse(BaseModel):
    """`POST /api/v1/chat/session:end` — квитанция закрытия сессии виджетом."""

    success: bool = True
    session_id: str
    status: str = "closed"
    closed_by: Optional[str] = "visitor"
