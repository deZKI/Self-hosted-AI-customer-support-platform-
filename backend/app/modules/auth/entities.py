"""Сущности auth (представления ресурсов API)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict



class AdminResponse(BaseModel):
    """Информация об администраторе"""

    id: int
    email: str
    name: str
    is_active: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

