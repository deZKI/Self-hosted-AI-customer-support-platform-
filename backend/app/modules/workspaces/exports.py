"""Публичная граница модуля `workspaces`.

Другие модули и app-слой импортируют только отсюда.
Загрузка ленивая (`__getattr__`), чтобы не плодить циклы импорта.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str | None]] = {
    "QuotaInfo": ("app.modules.workspaces.entities", "QuotaInfo"),
    "Workspace": ("app.modules.workspaces.models", "Workspace"),
    "WorkspaceQuota": ("app.modules.workspaces.models", "WorkspaceQuota"),
    "WorkspaceRepository": ("app.modules.workspaces.repository", "WorkspaceRepository"),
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
