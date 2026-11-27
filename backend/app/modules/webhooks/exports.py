"""Публичная граница модуля `webhooks`.

Другие модули и app-слой импортируют только отсюда.
Загрузка ленивая (`__getattr__`), чтобы не плодить циклы импорта.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str | None]] = {
    "SIGNATURE_HEADER": ("app.modules.webhooks.service", "SIGNATURE_HEADER"),
    "WEBHOOK_MAX_ATTEMPTS": ("app.modules.webhooks.service", "WEBHOOK_MAX_ATTEMPTS"),
    "WEBHOOK_TIMEOUT_SECONDS": ("app.modules.webhooks.service", "WEBHOOK_TIMEOUT_SECONDS"),
    "Webhook": ("app.modules.webhooks.models", "Webhook"),
    "WebhookDelivery": ("app.modules.webhooks.models", "WebhookDelivery"),
    "build_payload": ("app.modules.webhooks.service", "build_payload"),
    "drain_pending_webhooks": ("app.modules.webhooks.service", "drain_pending_webhooks"),
    "enqueue_webhook": ("app.modules.webhooks.service", "enqueue_webhook"),
    "enqueue_webhook_for_agent_id": ("app.modules.webhooks.service", "enqueue_webhook_for_agent_id"),
    "service": ("app.modules.webhooks.service", None),
    "sign_payload": ("app.modules.webhooks.service", "sign_payload"),
    "webhook_delivery_scheduler": ("app.modules.webhooks.scheduler", "webhook_delivery_scheduler"),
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
