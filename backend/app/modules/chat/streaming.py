"""SSE helpers и коды ошибок стрима чата."""

from __future__ import annotations

from fastapi import HTTPException, status

from app.common.sse import sse_event

# Таймауты чтения провайдера (не держим PG во время ожидания токенов).
STREAM_FIRST_TOKEN_TIMEOUT_SECONDS = 15.0
STREAM_MAX_DURATION_SECONDS = 300.0
from app.modules.agents.exports.services import (
    AGENT_PAUSED_CODE,
    AGENT_PAUSED_DETAIL,
    API_KEY_MISSING_CODE,
    IDENTITY_MISMATCH_DETAIL,
    WIDGET_ORIGIN_NOT_ALLOWED_CODE,
    WIDGET_ORIGIN_NOT_ALLOWED_DETAIL,
)
from app.modules.chat.services.visitors import IDENTITY_MISMATCH


def get_stream_error_code(error: HTTPException) -> str:
    """HTTP-ошибки → коды SSE. Сначала типизированный ``code``, без парсинга detail."""
    typed = getattr(error, "code", None)
    if isinstance(typed, str) and typed:
        return typed

    if error.status_code == status.HTTP_404_NOT_FOUND:
        return "NOT_FOUND"
    if error.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
        return "RATE_LIMITED"
    if error.status_code == status.HTTP_410_GONE:
        return "AGENT_DELETED"
    if error.status_code == status.HTTP_403_FORBIDDEN:
        return "FORBIDDEN"
    if error.status_code == status.HTTP_400_BAD_REQUEST:
        return "BAD_REQUEST"
    return "CHAT_ERROR"


def get_safe_stream_error_message(code: str) -> str:
    """Безопасное для клиента сообщение об ошибке стрима."""
    messages = {
        "NOT_FOUND": "Requested resource was not found",
        "RATE_LIMITED": "Rate limit exceeded",
        WIDGET_ORIGIN_NOT_ALLOWED_CODE: WIDGET_ORIGIN_NOT_ALLOWED_DETAIL,
        IDENTITY_MISMATCH: (
            "Your identity could not be verified. Refresh the page or sign in again."
        ),
        IDENTITY_MISMATCH_DETAIL: (
            "Your identity could not be verified. Refresh the page or sign in again."
        ),
        "FORBIDDEN": "Request was denied",
        AGENT_PAUSED_CODE: "This assistant is paused",
        "AGENT_DELETED": "This assistant is no longer available",
        "BAD_REQUEST": "Invalid chat request",
        API_KEY_MISSING_CODE: "Configure an LLM API key before chatting",
        "PERSISTENCE_ERROR": "Failed to save streamed chat response",
        "CHAT_ERROR": "Chat stream failed",
        "STREAM_TIMEOUT": "Chat stream timed out",
    }
    return messages.get(code, "Chat stream failed")


__all__ = [
    "get_stream_error_code",
    "get_safe_stream_error_message",
    "sse_event",
    # re-export для тестов, сравнивающих detail через streaming-константы
    "WIDGET_ORIGIN_NOT_ALLOWED_DETAIL",
    "WIDGET_ORIGIN_NOT_ALLOWED_CODE",
    "AGENT_PAUSED_DETAIL",
]
