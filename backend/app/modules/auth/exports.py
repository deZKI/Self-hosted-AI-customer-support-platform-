"""Публичная граница модуля `auth`.

Другие модули и app-слой импортируют только отсюда.
Загрузка ленивая (`__getattr__`), чтобы не плодить циклы импорта.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str | None]] = {
    "AuthService": ("app.modules.auth.service", "AuthService"),
    "get_current_admin": ("app.modules.auth.router", "get_current_admin"),
    "require_admin_or_super_admin": ("app.modules.auth.router", "require_admin_or_super_admin"),
    "require_chat_operator": ("app.modules.auth.router", "require_chat_operator"),
    "require_super_admin": ("app.modules.auth.router", "require_super_admin"),
    "router": ("app.modules.auth.router", "router"),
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
