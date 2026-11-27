"""Публичная граница модуля `leads`.

Другие модули и app-слой импортируют только отсюда.
Загрузка ленивая (`__getattr__`), чтобы не плодить циклы импорта.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str | None]] = {
    "Lead": ("app.modules.leads.models", "Lead"),
    "LeadService": ("app.modules.leads.service", "LeadService"),
    "SOURCE_PRECHAT": ("app.modules.leads.service", "SOURCE_PRECHAT"),
    "TranscriptEmailResponse": ("app.modules.leads.schemas", "TranscriptEmailResponse"),
    "router": ("app.modules.leads.router", "router"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    try:
        module_path, attr = _EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc
    module = importlib.import_module(module_path)
    value = module if attr is None else getattr(module, attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))
