"""Константы модуля Chat."""

from __future__ import annotations

# Лимиты вложений (#71) — wire-схемы импортируют отсюда / из schemas.
ATTACHMENT_MAX_FILES = 5
ATTACHMENT_MAX_FILE_BYTES = 5 * 1024 * 1024

# Лимиты macros (#74).
MACRO_NAME_MAX_LENGTH = 200
MACRO_BODY_MAX_LENGTH = 2500
