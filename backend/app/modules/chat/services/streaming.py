"""SSE/stream helpers и коды ошибок стрима.

Строки detail совпадают с `agents.deps` (без импорта agents — иначе цикл
`chat.exports → streaming → agents.deps → chat.exports`).
"""

from __future__ import annotations

from fastapi import HTTPException, status

from app.modules.chat.services.sse import sse_event
from app.modules.chat.services.visitor_identity import IDENTITY_MISMATCH
from app.modules.chat.services.websocket import manager as websocket_manager

# Синхрон с app.modules.agents.deps — не импортировать оттуда при load exports.
WIDGET_ORIGIN_NOT_ALLOWED_DETAIL = "Widget origin not allowed"
WIDGET_ORIGIN_NOT_ALLOWED_CODE = "ORIGIN_NOT_ALLOWED"
AGENT_PAUSED_DETAIL = "Agent is paused"
IDENTITY_MISMATCH_DETAIL = IDENTITY_MISMATCH


def get_stream_error_code(error: HTTPException) -> str:
    """HTTP-ошибки → коды, удобные для SSE-стрима."""
    detail = str(error.detail)

    if error.status_code == status.HTTP_404_NOT_FOUND:
        return "NOT_FOUND"
    if error.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
        # #62: дневной лимит сообщений снят; 429 здесь только per-minute rate limit посетителя.
        return "RATE_LIMITED"
    if error.status_code == status.HTTP_410_GONE:
        return "AGENT_DELETED"
    if error.status_code == status.HTTP_403_FORBIDDEN:
        if detail == WIDGET_ORIGIN_NOT_ALLOWED_DETAIL:
            return WIDGET_ORIGIN_NOT_ALLOWED_CODE
        if detail == AGENT_PAUSED_DETAIL:
            return "AGENT_PAUSED"
        # #46: отказ identity — отдельный code для виджета, не общий FORBIDDEN.
        if detail == IDENTITY_MISMATCH_DETAIL:
            return IDENTITY_MISMATCH
        return "FORBIDDEN"
    if error.status_code == status.HTTP_400_BAD_REQUEST:
        if detail == "Agent has no LLM API key configured":
            return "API_KEY_MISSING"
        return "BAD_REQUEST"
    return "CHAT_ERROR"


def get_safe_stream_error_message(code: str) -> str:
    """Безопасное для клиента сообщение об ошибке стрима."""
    messages = {
        "NOT_FOUND": "Requested resource was not found",
        "RATE_LIMITED": "Rate limit exceeded",
        WIDGET_ORIGIN_NOT_ALLOWED_CODE: WIDGET_ORIGIN_NOT_ALLOWED_DETAIL,
        # #46: фраза для посетителя — обычно stale hash или отсутствие `identify()` на хосте.
        IDENTITY_MISMATCH: (
            "Your identity could not be verified. Refresh the page or sign in again."
        ),
        "FORBIDDEN": "Request was denied",
        "AGENT_PAUSED": "This assistant is paused",
        "AGENT_DELETED": "This assistant is no longer available",
        "BAD_REQUEST": "Invalid chat request",
        "API_KEY_MISSING": "Configure an LLM API key before chatting",
        "PERSISTENCE_ERROR": "Failed to save streamed chat response",
        "CHAT_ERROR": "Chat stream failed",
        "STREAM_TIMEOUT": "Chat stream timed out",
    }
    return messages.get(code, "Chat stream failed")


__all__ = [
    "get_stream_error_code",
    "get_safe_stream_error_message",
    "sse_event",
    "websocket_manager",
]
