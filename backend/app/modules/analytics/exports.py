"""Публичная граница модуля `analytics`.

Другие модули и app-слой импортируют только отсюда.
Загрузка ленивая (`__getattr__`), чтобы не плодить циклы импорта.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str | None]] = {
    "CSV_COLUMNS": ("app.modules.analytics.service", "CSV_COLUMNS"),
    "TILE_METRICS": ("app.modules.analytics.router", "TILE_METRICS"),
    "UTF8_BOM": ("app.modules.analytics.service", "UTF8_BOM"),
    "build_csv": ("app.modules.analytics.service", "build_csv"),
    "build_tile": ("app.modules.analytics.service", "build_tile"),
    "csv_cell": ("app.modules.analytics.service", "csv_cell"),
    "frozen_metric": ("app.modules.analytics.service", "frozen_metric"),
    "resolve_window": ("app.modules.analytics.service", "resolve_window"),
    "router": ("app.modules.analytics.router", "router"),
    "window_label": ("app.modules.analytics.service", "window_label"),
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
