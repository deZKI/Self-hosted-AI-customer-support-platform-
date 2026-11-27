"""Сущности macros (представления ресурсов API)."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict


# ========== #74: макросы ответов оператора ==========

class MacroPayload(BaseModel):
    """Сохранённый ответ, как `/api/v1/admin/macros`.

    В scope workspace: macro чужого workspace — тот же 404, что и отсутствующий;
    `workspace_id` эхом для assert консоли, не для маршрутизации.
    """

    id: str
    workspace_id: Optional[int] = None
    name: str
    body: str
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

