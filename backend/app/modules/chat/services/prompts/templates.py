"""Безопасная загрузка встроенных шаблонов промптов чата.

Шаблоны лежат рядом с пакетом (`prompts/*.md`), не зависят от cwd.
Загружаются только имена из whitelist — без path traversal по вводу вызывающего.
Текст пользователя / RAG склеивается в Python; через format-подстановку не проходит.
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

from app.common.prompts import clear_prompt_cache as _clear_common_cache
from app.common.prompts import load_prompt as _load_prompt

_PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"

CHAT_TEMPLATE_NAMES = frozenset(
    {
        "rag_context",
        "citations",
        "fixed_facts",
        "curated_qa",
        "procedure",
        "attachments",
        "page_context_before",
        "page_context_after",
        "no_answer",
    }
)


def load_prompt(
    name: str,
    *,
    directory: Path | None = None,
    whitelist: frozenset[str] | None = None,
    params: Mapping[str, object] | None = None,
) -> str:
    """Загрузить шаблон из whitelist `.md` и при необходимости подставить `{params}`."""
    return _load_prompt(
        name,
        directory=directory or _PROMPTS_DIR,
        whitelist=whitelist or CHAT_TEMPLATE_NAMES,
        params=params,
    )


def load_chat_prompt(name: str, **params: object) -> str:
    """Загрузить шаблон конвейера чата из `chat/prompts/`."""
    return load_prompt(name, params=params or None)


def clear_prompt_cache() -> None:
    """Сбросить кэш текста шаблонов (тесты / hot-reload)."""
    _clear_common_cache()
