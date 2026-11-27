"""Сущности вложений."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict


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
