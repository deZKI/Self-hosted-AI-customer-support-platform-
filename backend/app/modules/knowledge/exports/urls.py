"""HTTP-точки подключения модуля knowledge."""

from app.modules.knowledge.routers import api_router

router = api_router

__all__ = [
    "api_router",
    "router",
]
