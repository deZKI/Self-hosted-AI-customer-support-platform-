"""Репозитории модуля Knowledge (только свои сущности)."""

from app.modules.knowledge.constants import URL_DOC_PREFIX, url_document_filename
from app.modules.knowledge.repositories.document_repository import DocumentRepository
from app.modules.knowledge.repositories.kb_repository import KnowledgeRepository
from app.modules.knowledge.repositories.qa_repository import QaRepository
from app.modules.knowledge.repositories.url_repository import UrlRepository

__all__ = [
    "KnowledgeRepository",
    "QaRepository",
    "UrlRepository",
    "DocumentRepository",
    "url_document_filename",
    "URL_DOC_PREFIX",
]
