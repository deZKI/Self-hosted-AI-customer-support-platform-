"""Безопасная загрузка текстовых шаблонов из whitelist-файлов."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Mapping


class _FormatDict(dict):
    """Неизвестные ``{placeholders}`` оставляет как есть вместо KeyError."""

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
    directory: Path,
    whitelist: frozenset[str],
    params: Mapping[str, object] | None = None,
) -> str:
    """Загрузить шаблон из whitelist ``.md`` и при необходимости подставить params."""
    path = _resolve_path(name, directory, whitelist)
    text = _read_template(str(path))
    if not params:
        return text
    return text.format_map(_FormatDict({k: str(v) for k, v in params.items()}))


def clear_prompt_cache() -> None:
    """Сбросить кэш текста шаблонов (тесты / hot-reload)."""
    _read_template.cache_clear()
