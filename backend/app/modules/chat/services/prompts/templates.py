"""Безопасная загрузка встроенных шаблонов промптов чата.

Шаблоны лежат рядом с пакетом (`prompts/*.md`), не зависят от cwd.
Загружаются только имена из whitelist — без path traversal по вводу вызывающего.
Текст пользователя / RAG склеивается в Python; через format-подстановку не проходит.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Mapping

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


class _FormatDict(dict):
    """Неизвестные `{placeholders}` оставляет как есть вместо KeyError."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _resolve_path(name: str, directory: Path, whitelist: frozenset[str]) -> Path:
    if name not in whitelist:
        raise ValueError(f"Unknown prompt template: {name!r}")
    path = (directory / f"{name}.md").resolve()
    if not str(path).startswith(str(directory.resolve())):
        raise ValueError(f"Prompt template path escapes package dir: {name!r}")
    if not path.is_file():
        raise FileNotFoundError(f"Prompt template missing: {path}")
    return path


@lru_cache(maxsize=64)
def _read_template(path_str: str) -> str:
    return Path(path_str).read_text(encoding="utf-8").strip()


def load_prompt(
    name: str,
    *,
    directory: Path | None = None,
    whitelist: frozenset[str] | None = None,
    params: Mapping[str, object] | None = None,
) -> str:
    """Загрузить шаблон из whitelist `.md` и при необходимости подставить `{params}`."""
    directory = directory or _PROMPTS_DIR
    whitelist = whitelist or CHAT_TEMPLATE_NAMES
    path = _resolve_path(name, directory, whitelist)
    text = _read_template(str(path))
    if not params:
        return text
    # Подставляем только известные ключи; неизвестные скобки остаются буквальным текстом.
    return text.format_map(_FormatDict({k: str(v) for k, v in params.items()}))


def load_chat_prompt(name: str, **params: object) -> str:
    """Загрузить шаблон конвейера чата из `chat/prompts/`."""
    return load_prompt(name, params=params or None)


def clear_prompt_cache() -> None:
    """Сбросить кэш текста шаблонов (тесты / hot-reload)."""
    _read_template.cache_clear()