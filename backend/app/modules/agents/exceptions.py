"""Типизированные HTTP-ошибки модуля agents со стабильными machine codes.

Транспорт (routers / SSE) мапит ``code`` без сравнения человекочитаемого
``detail``. Публичные строки ``detail`` и коды не меняем — контракт виджета.
"""

from __future__ import annotations

from fastapi import HTTPException, status

# --- стабильные публичные коды / тексты (виджет, SSE) -------------------------
# IDENTITY_MISMATCH совпадает с chat.services.visitors.IDENTITY_MISMATCH —
# без импорта chat (agents не зависит от chat на уровне exceptions).

WIDGET_ORIGIN_NOT_ALLOWED_DETAIL = "Widget origin not allowed"
WIDGET_ORIGIN_NOT_ALLOWED_CODE = "ORIGIN_NOT_ALLOWED"
AGENT_PAUSED_DETAIL = "Agent is paused"
AGENT_PAUSED_CODE = "AGENT_PAUSED"
AGENT_DELETED_DETAIL = "Agent is deleted"
AGENT_DELETED_CODE = "AGENT_DELETED"
IDENTITY_MISMATCH = "identity_mismatch"
IDENTITY_MISMATCH_DETAIL = IDENTITY_MISMATCH
API_KEY_MISSING_DETAIL = "Agent has no LLM API key configured"
API_KEY_MISSING_CODE = "API_KEY_MISSING"


class AgentHTTPError(HTTPException):
    """HTTPException с полем ``code`` для SSE / клиентов.

    ``detail`` остаётся человекочитаемой строкой (как раньше); ``code`` —
    стабильный машинный токен, по которому стрим выбирает событие.
    """

    def __init__(self, status_code: int, *, code: str, detail: str) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


def widget_origin_forbidden() -> AgentHTTPError:
    return AgentHTTPError(
        status.HTTP_403_FORBIDDEN,
        code=WIDGET_ORIGIN_NOT_ALLOWED_CODE,
        detail=WIDGET_ORIGIN_NOT_ALLOWED_DETAIL,
    )


def identity_mismatch_forbidden() -> AgentHTTPError:
    return AgentHTTPError(
        status.HTTP_403_FORBIDDEN,
        code=IDENTITY_MISMATCH_DETAIL,
        detail=IDENTITY_MISMATCH_DETAIL,
    )


def agent_paused_forbidden() -> AgentHTTPError:
    return AgentHTTPError(
        status.HTTP_403_FORBIDDEN,
        code=AGENT_PAUSED_CODE,
        detail=AGENT_PAUSED_DETAIL,
    )


def agent_deleted_gone() -> AgentHTTPError:
    return AgentHTTPError(
        status.HTTP_410_GONE,
        code=AGENT_DELETED_CODE,
        detail=AGENT_DELETED_DETAIL,
    )


def api_key_missing_bad_request() -> AgentHTTPError:
    return AgentHTTPError(
        status.HTTP_400_BAD_REQUEST,
        code=API_KEY_MISSING_CODE,
        detail=API_KEY_MISSING_DETAIL,
    )
