"""Репозитории модуля Knowledge (крупный модуль — пакет repositories/)."""

from app.modules.knowledge.repositories.kb_repository import KnowledgeRepository
from app.modules.knowledge.repositories.qa_repository import QaRepository
from app.modules.knowledge.repositories.url_repository import (
    UrlRepository,
    url_document_filename,
)

__all__ = [
    "KnowledgeRepository",
    "QaRepository",
    "UrlRepository",
    "url_document_filename",
]
