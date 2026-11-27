"""Парсинг ISO-8601 из query/body (общие для admin API)."""

from __future__ import annotations

import re
from datetime import datetime, timezone

#: `2026-01-01T00:00:00+08:00` без encoding приходит как `...00:00 08:00`
#: (`+` в query = пробел). Восстанавливаем знак offset.
_UNENCODED_OFFSET = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?) (\d{2}:?\d{2})$"
)


def parse_iso_datetime(value: str, *, field: str = "timestamp") -> datetime:
    """ISO-8601 → aware datetime (UTC, если tz не указан).

    Поддерживает суффикс ``Z`` и «раскодированный» ``+`` offset (пробел вместо плюса).
    При ошибке — ``ValueError`` с текстом про ``field`` (caller мапит в HTTP 400).
    """
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    unencoded = _UNENCODED_OFFSET.match(text)
    if unencoded:
        text = f"{unencoded.group(1)}+{unencoded.group(2)}"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as error:
        raise ValueError(f"`{field}` must be an ISO-8601 timestamp") from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed
