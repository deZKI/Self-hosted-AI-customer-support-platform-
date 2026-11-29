"""HTTP-точки подключения модуля chat."""

from app.modules.chat.routers import (
    admin_sessions_router,
    api_router,
    attachments_router,
    macros_router,
    sessions_router,
)

# Единая точка монтирования основного API чата.
router = api_router

__all__ = [
    "admin_sessions_router",
    "api_router",
    "attachments_router",
    "macros_router",
    "router",
    "sessions_router",
]
