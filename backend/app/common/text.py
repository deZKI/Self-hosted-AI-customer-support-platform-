"""Общие текстовые хелперы."""

from __future__ import annotations

from typing import Any


def clip_text(
    value: Any,
    max_length: int,
    *,
    fallback: str = "",
) -> str:
    """Строка для ответа/лога: strip, fallback при пустом, обрезка по длине."""
    text = str(value).strip() or fallback
    return text[:max_length]
