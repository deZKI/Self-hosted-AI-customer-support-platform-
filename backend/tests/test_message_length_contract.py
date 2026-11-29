"""Один лимит длины в схеме, widget и Playground.
"""


import re
from pathlib import Path

import pytest

from app.modules.chat.schemas import ChatRequest
BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
WIDGET_SOURCE = REPO_ROOT / "widget" / "src" / "BasjooWidget.tsx"
CONSOLE_LIMITS = REPO_ROOT / "frontend" / "src" / "lib" / "limits.ts"
PLAYGROUND = REPO_ROOT / "frontend" / "src" / "views" / "Playground.tsx"
AUTH_CONTEXT = REPO_ROOT / "frontend" / "src" / "context" / "AuthContext.tsx"


def _schema_max_length() -> int:
    """The number the request schema actually enforces, read off the model."""
    field = ChatRequest.model_fields["message"]
    for constraint in field.metadata:
        limit = getattr(constraint, "max_length", None)
        if limit is not None:
            return int(limit)
    raise AssertionError("ChatRequest.message has no max_length constraint")


def _reject_length(max_length: int) -> None:
    """One character past the cap must be a validation error, not accepted."""
    with pytest.raises(Exception):
        ChatRequest(agent_id="a", message="A" * (max_length + 1))
    ChatRequest(agent_id="a", message="A" * max_length)


def _declared(source: str) -> int:
    match = re.search(
        r"export const MAX_MESSAGE_LENGTH = (\d+)", source
    )
    assert match, "MAX_MESSAGE_LENGTH is not exported as a literal"
    return int(match.group(1))


# --------------------------------------------------------------- the contract


def test_schema_rejects_exactly_one_past_the_cap() -> None:
    """Пин границы — тихая смена схемы = красный тест."""
    max_length = _schema_max_length()
    assert max_length == 1000, (
        f"ChatRequest.message.max_length is {max_length}; the widget and the "
        "console are pinned to it — update all three together"
    )
    _reject_length(max_length)


def test_widget_constant_matches_schema() -> None:
    max_length = _schema_max_length()
    assert _declared(WIDGET_SOURCE.read_text(encoding="utf-8")) == max_length


def test_console_constant_matches_schema() -> None:
    max_length = _schema_max_length()
    assert _declared(CONSOLE_LIMITS.read_text(encoding="utf-8")) == max_length


# ---------------------------------------------- no second literal in either UI


def test_widget_uses_the_constant_never_a_second_literal() -> None:
    """Три места бага: attribute, guard и copy."""
    source = WIDGET_SOURCE.read_text(encoding="utf-8")

    assert 'maxlength="2000"' not in source
    assert "maxlength=\"${MAX_MESSAGE_LENGTH}\"" in source
    assert "message.length > 2000" not in source
    assert "message.length > MAX_MESSAGE_LENGTH" in source
    assert "max 2000 characters" not in source

    # Ветка 422: отказ по длине — `messageTooLong`, не `sendFailed`.
    assert "string_too_long" in source
    # A Pydantic 422 body carries `detail` as a LIST; stringifying it produced
    # "[object Object]" and lost the cause.
    assert "Array.isArray(raw)" in source


def test_console_playground_uses_the_constant_and_names_the_cause() -> None:
    source = PLAYGROUND.read_text(encoding="utf-8")

    assert "import { MAX_MESSAGE_LENGTH } from '../lib/limits'" in source
    assert "MAX_MESSAGE_LENGTH" in source
    # Лимит на точке схода всех входных путей.
    assert "value.slice(0, MAX_MESSAGE_LENGTH)" in source
    # Ветка 422 — до generic fallback провайдера.
    too_long_at = source.index("string_too_long")
    api_error_at = source.index("errors.aiApiError")
    assert too_long_at < api_error_at, (
        "the string_too_long branch must be reachable before the generic "
        "errors.aiApiError fallback"
    )


# ------------------------------------------------- the login locale (spec 2c)


def test_login_sends_the_spa_language_not_the_browser_header() -> None:
    """`/login` answered in Chinese with the SPA in EN.

    The backend derives the sentence from `Accept-Language`; fetch's default is
    the browser's, so the SPA toggle was ignored. Both auth calls must declare
    the SPA's own language.
    """
    source = AUTH_CONTEXT.read_text(encoding="utf-8")

    assert '"Accept-Language": i18n?.language' in source
    for endpoint in ("/api/admin/login", "/api/admin/register"):
        call_at = source.index(endpoint)
        window = source[call_at : call_at + 400]
        assert "localeHeaders()" in window, f"{endpoint} does not send the SPA locale"
