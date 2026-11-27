"""Сущности сессии для admin API."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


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
    # #41/#72: identity из prechat
    contact_name: str | None = None
    contact_email: str | None = None
    human_replied_at: datetime | None = None
    message_count: int = 0
    created_at: datetime
    updated_at: datetime | None = None
    last_message: str | None = None
