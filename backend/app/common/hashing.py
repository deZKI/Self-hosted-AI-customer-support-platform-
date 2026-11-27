"""Хеширование и нормализация текста для дедупликации контента."""

from __future__ import annotations

import hashlib
import re

_WHITESPACE_RUN = re.compile(r"\s+")


def compute_content_hash(content: str) -> str:
    """SHA-256 сырого содержимого (дедупликация без нормализации пробелов)."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def normalise_page_text(content: str | None) -> str:
    """Нормализовать текст страницы перед хешем (#47, diffed refetch).

    Намеренно консервативно: пробелы → один пробел, хвостовой newline снят —
    CMS с переносами не вызывает полный re-embed. Без case fold, пунктуации и
    перестановки строк: разный реальный текст не должен дать один hash.
    """
    return _WHITESPACE_RUN.sub(" ", str(content or "")).strip()


def compute_item_hash(content: str | None) -> str:
    """Стабильный hash *нормализованного* текста страницы (``KbDocument.item_hash``)."""
    return hashlib.sha256(normalise_page_text(content).encode("utf-8")).hexdigest()
