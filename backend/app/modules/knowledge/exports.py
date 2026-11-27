"""Публичная граница модуля `knowledge`.

Другие модули и app-слой импортируют только отсюда.
Загрузка ленивая (`__getattr__`), чтобы не плодить циклы импорта.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str | None]] = {
    "KeywordHit": ("app.modules.knowledge.services.keyword_match", "KeywordHit"),
    "MIN_KEYWORD_LENGTH": ("app.modules.knowledge.services.keyword_match", "MIN_KEYWORD_LENGTH"),
    "match": ("app.modules.knowledge.services.keyword_match", "match"),
    "match_for_kb": ("app.modules.knowledge.services.keyword_match", "match_for_kb"),
    "normalize": ("app.modules.knowledge.services.keyword_match", "normalize"),

    "DocumentProcessingScheduler": ("app.modules.knowledge.scheduler", "DocumentProcessingScheduler"),
    "DocumentRepository": ("app.modules.knowledge.repositories", "DocumentRepository"),
    "KbChunk": ("app.modules.knowledge.models", "KbChunk"),
    "KbDocument": ("app.modules.knowledge.models", "KbDocument"),
    "KbDocumentProcessor": ("app.modules.knowledge.services.documents", "KbDocumentProcessor"),
    "KbRetrievalService": ("app.modules.knowledge.services.retrieval", "KbRetrievalService"),
    "KbService": ("app.modules.knowledge.services.kb", "KbService"),
    "KnowledgeBase": ("app.modules.knowledge.models", "KnowledgeBase"),
    "KnowledgeRepository": ("app.modules.knowledge.repositories", "KnowledgeRepository"),
    "PROCESSING_ERROR_MESSAGE_MAX_LENGTH": ("app.modules.knowledge.services.documents", "PROCESSING_ERROR_MESSAGE_MAX_LENGTH"),
    "QaItem": ("app.modules.knowledge.models", "QaItem"),
    "QaService": ("app.modules.knowledge.services.qa", "QaService"),
    "URLFetchScheduler": ("app.modules.knowledge.scheduler", "URLFetchScheduler"),
    "URLSource": ("app.modules.knowledge.models", "URLSource"),
    "UrlRepository": ("app.modules.knowledge.repositories", "UrlRepository"),
    "_create_qa_item": ("app.modules.knowledge.routers.qa", "_create_qa_item"),
    "_store_crawl_error": ("app.modules.knowledge.services.url", "_store_crawl_error"),
    "api_router": ("app.modules.knowledge.routers", "api_router"),
    "build_kb_sources_summary": ("app.modules.knowledge.services.sources", "build_kb_sources_summary"),
    "document_processing_scheduler": ("app.modules.knowledge.scheduler", "document_processing_scheduler"),
    "get_embedding_api_key": ("app.modules.knowledge.services.documents", "get_embedding_api_key"),
    "process_url_refetch": ("app.modules.knowledge.services.url", "process_url_refetch"),
    "qa_embedding_hash": ("app.modules.knowledge.services.qa", "qa_embedding_hash"),
    "sanitise_upload_filename": ("app.common.files", "sanitise_upload_filename"),
    "url_fetch_scheduler": ("app.modules.knowledge.scheduler", "url_fetch_scheduler"),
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
