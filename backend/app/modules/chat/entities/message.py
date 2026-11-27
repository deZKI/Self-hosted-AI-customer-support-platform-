"""Сущности сообщений / feedback."""

from __future__ import annotations

from pydantic import BaseModel


class MessageFeedbackPayload(BaseModel):
    """Голос как хранится: `rating` на строке сообщения *посетителя*."""

    message_id: int
    assistant_message_id: int
    session_id: str
    rating: int
    cleared: bool = False
