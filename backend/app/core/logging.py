"""Централизованное логирование приложения.

Форматы:
- text — читаемый вывод для локальной разработки
- json — структурированные записи для продакшена

Контекст (request_id и поля операции) в contextvars, Filter внедряет их в каждый LogRecord.
В ``extra={"event": "..."}`` и прочих техполях остаётся EN; ``message`` — на русском.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import uuid
from contextlib import contextmanager
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from typing import Any, Iterator

# --- контекст ----------------------------------------------------------------

_request_id: ContextVar[str | None] = ContextVar("log_request_id", default=None)
_log_context: ContextVar[dict[str, Any]] = ContextVar("log_context", default={})

# Технические поля, допустимые в LogRecord / JSON.
CONTEXT_FIELD_NAMES = frozenset(
    {
        "request_id",
        "workspace_id",
        "agent_id",
        "session_id",
        "kb_id",
        "document_id",
        "lead_id",
        "provider",
        "model",
        "duration_ms",
        "input_tokens",
        "output_tokens",
        "results_count",
        "attempt",
        "error_code",
        "event",
        "job_id",
        "status_code",
        "method",
        "path",
    }
)

_SECRET_PATTERNS = (
    re.compile(r"(?i)(api[_-]?key|authorization|bearer|token|password|secret|jwt)\s*[:=]\s*\S+"),
    re.compile(r"(?i)postgresql(\+asyncpg)?://[^\s]+"),
    re.compile(r"(?i)sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)AQVN[A-Za-z0-9_\-]{8,}"),  # префиксы Yandex IAM
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\-\s()]{8,}\d)(?!\w)")


def new_request_id() -> str:
    return uuid.uuid4().hex


def get_request_id() -> str | None:
    return _request_id.get()


def set_request_id(request_id: str | None) -> Token:
    return _request_id.set(request_id)


def reset_request_id(token: Token) -> None:
    _request_id.reset(token)


def get_log_context() -> dict[str, Any]:
    return dict(_log_context.get() or {})


def bind_context(**fields: Any) -> Token:
    """Добавить поля в текущий контекст логирования; возвращает токен для сброса."""
    current = dict(_log_context.get() or {})
    for key, value in fields.items():
        if value is None:
            current.pop(key, None)
        else:
            current[key] = value
    return _log_context.set(current)


def reset_context(token: Token) -> None:
    _log_context.reset(token)


def clear_context() -> None:
    _log_context.set({})
    _request_id.set(None)


@contextmanager
def log_context(**fields: Any) -> Iterator[None]:
    token = bind_context(**fields)
    try:
        yield
    finally:
        reset_context(token)


def redact_secrets(text: str) -> str:
    """Убрать credentials, URL подключений, email и номера из текста."""
    if not text:
        return text
    redacted = text
    for pattern in _SECRET_PATTERNS:
        redacted = pattern.sub("[REDACTED]", redacted)
    redacted = _EMAIL_RE.sub("[REDACTED_EMAIL]", redacted)
    redacted = _PHONE_RE.sub("[REDACTED_PHONE]", redacted)
    return redacted


def safe_error_message(exc: BaseException) -> str:
    """Текст исключения, безопасный для логов — без секретов и PII."""
    return redact_secrets(f"{type(exc).__name__}: {exc}")


# --- форматтеры --------------------------------------------------------------

class ContextFilter(logging.Filter):
    """Внедрить request_id и привязанный контекст в каждую запись."""

    def filter(self, record: logging.LogRecord) -> bool:
        rid = _request_id.get()
        if rid and not getattr(record, "request_id", None):
            record.request_id = rid  # type: ignore[attr-defined]
        elif not hasattr(record, "request_id"):
            record.request_id = "-"  # type: ignore[attr-defined]

        for key, value in (_log_context.get() or {}).items():
            if not hasattr(record, key):
                setattr(record, key, value)
        return True


class TextFormatter(logging.Formatter):
    """Читаемый локальный формат: ``2026-11-27 12:00:00 | INFO | logger | message``."""

    default_time_format = "%Y-%m-%d %H:%M:%S"

    def format(self, record: logging.LogRecord) -> str:
        created = datetime.fromtimestamp(record.created).strftime(self.default_time_format)
        message = redact_secrets(record.getMessage())
        line = f"{created} | {record.levelname} | {record.name} | {message}"
        if record.exc_info:
            line = f"{line}\n{redact_secrets(self.formatException(record.exc_info))}"
        return line


class JsonFormatter(logging.Formatter):
    """Один JSON-объект на строку, Unicode не экранируется."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_secrets(record.getMessage()),
        }
        event = getattr(record, "event", None)
        if event:
            payload["event"] = event

        for name in CONTEXT_FIELD_NAMES:
            if name in {"event"}:
                continue
            value = getattr(record, name, None)
            if value is not None and value != "-":
                payload[name] = value

        if record.exc_info:
            payload["exc_info"] = redact_secrets(self.formatException(record.exc_info))

        return json.dumps(payload, ensure_ascii=False, default=str)


# --- настройка ---------------------------------------------------------------

_CONFIGURED = False


def setup_logging(
    level: str | None = None,
    log_format: str | None = None,
    *,
    stream: Any | None = None,
    force: bool = True,
) -> None:
    """Настроить корневой логгер один раз на процесс.

    ``force=True`` заменяет существующие handlers (после Alembic ``fileConfig`` и в тестах).
    """
    global _CONFIGURED

    from app.core.config import settings

    resolved_level = (level or settings.log_level or "INFO").upper()
    resolved_format = (log_format or getattr(settings, "log_format", None) or "text").lower()
    if resolved_format not in {"text", "json"}:
        resolved_format = "text"

    root = logging.getLogger()
    if force or not _CONFIGURED:
        for handler in list(root.handlers):
            root.removeHandler(handler)

        handler = logging.StreamHandler(stream or sys.stdout)
        handler.addFilter(ContextFilter())
        if resolved_format == "json":
            handler.setFormatter(JsonFormatter())
        else:
            handler.setFormatter(TextFormatter())

        root.addHandler(handler)
        root.setLevel(resolved_level)

        # Сторонние библиотеки тише, пока не включён DEBUG.
        if resolved_level != "DEBUG":
            logging.getLogger("httpx").setLevel(logging.WARNING)
            logging.getLogger("httpcore").setLevel(logging.WARNING)
            logging.getLogger("openai").setLevel(logging.WARNING)
            logging.getLogger("urllib3").setLevel(logging.WARNING)

        _CONFIGURED = True
    else:
        root.setLevel(resolved_level)


def extra_fields(**fields: Any) -> dict[str, Any]:
    """Собрать ``extra=`` только из известных технических полей."""
    out: dict[str, Any] = {}
    for key, value in fields.items():
        if value is None:
            continue
        if key not in CONTEXT_FIELD_NAMES and key != "event":
            # Произвольные техключи — плоские простые типы.
            if not isinstance(value, (str, int, float, bool)):
                continue
        out[key] = value
    return out


def log_event(
    logger: logging.Logger,
    level: int,
    message: str,
    *args: Any,
    event: str | None = None,
    **fields: Any,
) -> None:
    """Записать русское message с английским ``event`` и техполями."""
    extra = extra_fields(event=event, **fields)
    logger.log(level, message, *args, extra=extra)


def ensure_logging_after_alembic() -> None:
    """Восстановить логирование приложения, если Alembic ``fileConfig`` сменил handlers."""
    root = logging.getLogger()
    has_app_formatter = any(
        isinstance(getattr(handler, "formatter", None), (TextFormatter, JsonFormatter))
        for handler in root.handlers
    )
    if not has_app_formatter:
        setup_logging(force=True)
