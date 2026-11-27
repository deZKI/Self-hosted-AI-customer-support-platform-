"""Константы модуля Knowledge."""

from __future__ import annotations

import os
from pathlib import Path

from app.core.config import settings

# Корень загрузок: ``UPLOAD_ROOT/<workspace_id>/<kb_id>/<doc_id>/<file>``.
UPLOAD_ROOT = Path(os.environ.get("KB_UPLOAD_ROOT", "/app/data/kb_uploads"))

# Текст для probe embedding-провайдера при create/reset KB.
PROBE_TEXT = "basjoo-capability-probe"
PROBE_ERROR_MAX_LENGTH = 300

# Дефолтные base URL по провайдеру; для `custom` base URL обязателен.
# `local` — self-hosted TEI (OpenAI-совместимый /v1/embeddings).
PROVIDER_DEFAULT_BASE_URLS = {
    "jina": "https://api.jina.ai/v1",
    "siliconflow": "https://api.siliconflow.cn/v1",
    "local": settings.local_embedding_base_url,
}

# Префикс имён документов, производных от URL (LIKE escape).
URL_DOC_PREFIX = "url\\_%"


def url_document_filename(url_id: int) -> str:
    """Имя KbDocument, порождённого из URLSource.id."""
    return f"url_{url_id}.txt"

PROCESSING_ERROR_MESSAGE_MAX_LENGTH = 500
PROCESSING_ERROR_MESSAGE_FALLBACK = "DOCUMENT_PROCESSING_FAILED"

MAX_UPLOAD_FILENAME_LENGTH = 200
WINDOWS_RESERVED_BASENAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

# Поля KB, допустимые в partial update.
UPDATABLE_FIELDS = {
    "name",
    "chunk_size",
    "chunk_overlap",
    "embedding_provider",
    "embedding_model",
    "embedding_base_url",
    "embedding_api_key",
}

EMBEDDING_FIELDS = {
    "embedding_provider",
    "embedding_model",
    "embedding_base_url",
    "embedding_api_key",
}

EXT_TO_MIME = {
    "txt": "text/plain",
    "md": "text/markdown",
    "html": "text/html",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

# Q&A write-time лимиты (#60).
MAX_QA_KEYWORDS = 20
MAX_QA_KEYWORD_LENGTH = 40
