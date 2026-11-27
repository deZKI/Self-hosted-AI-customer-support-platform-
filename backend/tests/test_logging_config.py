"""
Централизованное логирование: форматы, уровни, request_id, редактирование секретов, безопасность Alembic.
"""

from __future__ import annotations

import json
import logging
from io import StringIO

import pytest

from app.core.logging import (
    bind_context,
    clear_context,
    ensure_logging_after_alembic,
    get_request_id,
    log_event,
    redact_secrets,
    reset_context,
    safe_error_message,
    set_request_id,
    setup_logging,
)


@pytest.fixture(autouse=True)
def _reset_logging_state():
    clear_context()
    yield
    clear_context()
    setup_logging(level="INFO", log_format="text", force=True)


def test_text_format_includes_cyrillic_and_logger_name():
    stream = StringIO()
    setup_logging(level="INFO", log_format="text", stream=stream, force=True)
    logger = logging.getLogger("app.modules.knowledge.services.retrieval")
    logger.info("Поиск по базе знаний завершён")
    line = stream.getvalue().strip()
    assert "INFO" in line
    assert "app.modules.knowledge.services.retrieval" in line
    assert "Поиск по базе знаний завершён" in line
    assert " | " in line


def test_json_format_unicode_and_event_fields():
    stream = StringIO()
    setup_logging(level="INFO", log_format="json", stream=stream, force=True)
    set_request_id("req-abc")
    token = bind_context(agent_id="agt_1", kb_id="kb_2")
    try:
        logger = logging.getLogger("app.modules.knowledge.services.retrieval")
        log_event(
            logger,
            logging.INFO,
            "Поиск по базе знаний завершён",
            event="knowledge.retrieval.completed",
            results_count=5,
            duration_ms=120,
        )
    finally:
        reset_context(token)

    payload = json.loads(stream.getvalue().strip())
    assert payload["level"] == "INFO"
    assert payload["logger"] == "app.modules.knowledge.services.retrieval"
    assert payload["message"] == "Поиск по базе знаний завершён"
    assert payload["event"] == "knowledge.retrieval.completed"
    assert payload["request_id"] == "req-abc"
    assert payload["agent_id"] == "agt_1"
    assert payload["kb_id"] == "kb_2"
    assert payload["results_count"] == 5
    assert payload["duration_ms"] == 120
    assert "timestamp" in payload


def test_log_level_filters_debug():
    stream = StringIO()
    setup_logging(level="WARNING", log_format="text", stream=stream, force=True)
    logger = logging.getLogger("app.core.logging_test_level")
    logger.debug("скрыто")
    logger.info("тоже скрыто")
    logger.warning("видно")
    out = stream.getvalue()
    assert "скрыто" not in out
    assert "видно" in out


def test_request_id_round_trip():
    assert get_request_id() is None
    set_request_id("rid-1")
    assert get_request_id() == "rid-1"


@pytest.mark.parametrize(
    "raw,needle",
    [
        ("api_key=sk-abcdefghijklmnop", "[REDACTED]"),
        ("Authorization: Bearer abc.def.ghi", "[REDACTED]"),
        ("postgresql+asyncpg://user:secret@host:5432/db", "[REDACTED]"),
        ("contact me@example.com please", "[REDACTED_EMAIL]"),
        ("call +7 900 123-45-67 now", "[REDACTED_PHONE]"),
    ],
)
def test_redact_secrets_and_pii(raw, needle):
    assert needle in redact_secrets(raw)
    assert "sk-abcdefghijklmnop" not in redact_secrets(raw)
    assert "secret@host" not in redact_secrets(raw)


def test_safe_error_message_redacts_connection_string():
    exc = RuntimeError("connect failed postgresql+asyncpg://basjoo:s3cret@db/basjoo")
    text = safe_error_message(exc)
    assert "s3cret" not in text
    assert "[REDACTED]" in text
    assert "RuntimeError" in text


def test_ensure_logging_after_alembic_restores_app_handler():
    """
Имитация: fileConfig Alembic подменяет root handlers, затем восстановление.
    """
    from app.core.logging import JsonFormatter, TextFormatter

    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    bare = logging.StreamHandler(StringIO())
    bare.setFormatter(logging.Formatter("%(message)s"))
    root.addHandler(bare)

    # No app formatter yet → ensure must reconfigure.
    ensure_logging_after_alembic()
    assert any(
        isinstance(h.formatter, (JsonFormatter, TextFormatter)) for h in root.handlers
    )

    # Already configured with our formatter → ensure must not wipe a custom stream.
    stream = StringIO()
    setup_logging(level="INFO", log_format="json", stream=stream, force=True)
    ensure_logging_after_alembic()
    logging.getLogger("app.test").info("Миграции применены")
    assert "Миграции применены" in stream.getvalue()


def test_lazy_percent_formatting_not_eager_fstring_requirement():
    stream = StringIO()
    setup_logging(level="INFO", log_format="text", stream=stream, force=True)
    logger = logging.getLogger("app.test.lazy")
    document_id = "doc_1"
    chunks = 3
    logger.info(
        "Индексация документа завершена: document_id=%s, chunks=%s",
        document_id,
        chunks,
    )
    assert "doc_1" in stream.getvalue()
    assert "chunks=3" in stream.getvalue()
