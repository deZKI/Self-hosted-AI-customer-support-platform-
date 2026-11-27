"""Wire-схемы feedback."""

from __future__ import annotations

from pydantic import BaseModel, Field


class MessageFeedbackRequest(BaseModel):
    """Оценка хода ассистента: 1 вверх, -1 вниз, 0 сброс."""

    value: int = Field(..., description="1 up, -1 down, 0 clear")
