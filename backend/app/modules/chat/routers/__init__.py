"""HTTP-роутеры модуля Chat."""

from fastapi import APIRouter

from app.modules.chat.routers.admin_sessions import router as admin_sessions_router
from app.modules.chat.routers.attachments import router as attachments_router
from app.modules.chat.routers.chat import router as chat_router
from app.modules.chat.routers.macros import router as macros_router
from app.modules.chat.routers.sessions import router as sessions_router

api_router = APIRouter()
api_router.include_router(chat_router)
api_router.include_router(sessions_router)
api_router.include_router(admin_sessions_router)

__all__ = [
    "api_router",
    "chat_router",
    "sessions_router",
    "admin_sessions_router",
    "attachments_router",
    "macros_router",
]
