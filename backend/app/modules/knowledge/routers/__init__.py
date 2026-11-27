"""HTTP-роутеры модуля Knowledge."""

from fastapi import APIRouter

from app.modules.knowledge.routers.knowledge_bases import router as knowledge_bases_router
from app.modules.knowledge.routers.sources import router as sources_router
from app.modules.knowledge.routers.documents import router as documents_router
from app.modules.knowledge.routers.qa import router as qa_router

api_router = APIRouter()
api_router.include_router(knowledge_bases_router)
api_router.include_router(sources_router)
api_router.include_router(documents_router)
api_router.include_router(qa_router)

__all__ = [
    "api_router",
    "knowledge_bases_router",
    "sources_router",
    "documents_router",
    "qa_router",
]
