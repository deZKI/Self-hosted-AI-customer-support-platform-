"""Сущности leads (представления ресурсов API)."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel



class LeadPayload(BaseModel):
    """Один лид, как рисует дашборд."""

    id: str
    agent_id: str
    session_id: Optional[str] = None
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    message: Optional[str] = None
    source: str = "offline-form"
    page_url: Optional[str] = None
    contacted: bool = False
    contacted_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

