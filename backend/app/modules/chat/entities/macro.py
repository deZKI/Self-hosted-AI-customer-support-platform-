"""Сущности macros (представления ресурсов API)."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict


class MacroPayload(BaseModel):
    """Сохранённый ответ, как `/api/v1/admin/macros`."""

    id: str
    workspace_id: Optional[int] = None
    name: str
    body: str
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)
