"""Сущности knowledge (представления ресурсов API)."""

from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator



class URLItem(BaseModel):
    """Элемент URL"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    url: str
    normalized_url: str
    status: Literal["pending", "fetching", "success", "failed"]
    title: Optional[str] = None
    last_fetch_at: Optional[datetime] = None
    is_indexed: bool = False
    created_at: datetime
    updated_at: Optional[datetime] = None
    # Диагностика индексации KB
    indexing_status: Optional[Literal["pending", "processing", "ready", "error"]] = None
    indexing_error: Optional[str] = None
    last_error: Optional[str] = None




# ========== Схемы загрузки файлов ==========


class FileItem(BaseModel):
    """Элемент файла"""

    model_config = ConfigDict(from_attributes=True)

    id: str
    filename: str
    file_size: Optional[int] = None
    file_type: Optional[str] = Field(None, description="MIME type of the file (e.g., 'text/plain', 'application/pdf')")
    status: Literal["uploading", "processing", "ready", "failed", "pending"] = (
        "uploading"
    )
    # Локализованное безопасное предложение для клиента (legacy readers).
    error_message: Optional[str] = None
    # #47: сохранённая upstream-причина, дословно
    # (`401 Unauthorized from https://api.openai.com/v1/embeddings`). Null, если
    # процессор не записал причину — UI падает на `error_message`. Намеренно без
    # перевода: это слова провайдера.
    error_detail: Optional[str] = None
    # #47 двухфазная загрузка: фаза ingest строки
    # (`uploaded` | `parsing` | `chunking` | `embedding` | `indexing` | `done`).
    processing_stage: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime] = None



class KbAgentRef(BaseModel):
    """Ссылка на agent в детальном payload KB"""

    id: str
    name: str



class KbDetail(BaseModel):
    """Детали KB (конфиг, счётчики, привязанный agent)"""

    id: str
    name: str
    workspace_id: Optional[int] = None
    embedding_provider: str
    embedding_model: str
    embedding_base_url: Optional[str] = None
    embedding_batch_size: int = 4
    embedding_dimension: Optional[int] = None
    chunk_size: int = 512
    chunk_overlap: int = 64
    status: str = "active"
    is_locked: bool = False
    error_message: Optional[str] = None
    document_count: int = 0
    ready_document_count: int = 0
    total_chunks: int = 0
    bound_agent: Optional[KbAgentRef] = None




# ========== Схемы сводки источников ==========


class SourcesURLSummary(BaseModel):
    """Статистика URL-источников"""

    total: int = Field(..., description="Всего URL")
    indexed: int = Field(..., description="Проиндексировано")
    pending: int = Field(..., description="Ожидают индексации")
    total_size_kb: float = Field(..., description="Общий размер (КБ)")




class SourcesFileSummary(BaseModel):
    """Статистика файловых источников"""

    total: int = Field(..., description="Всего файлов")
    ready: int = Field(..., description="Готово")
    processing: int = Field(..., description="В обработке")
    total_size_kb: float = Field(..., description="Общий размер (КБ)")



# ========== Curated Q&A и procedures (#39) ==========

class QaItemPayload(BaseModel):
    """Одна curated Q&A пара, как отдаёт admin API."""

    id: str
    kb_id: str
    question: str
    answer: str
    enabled: bool
    hits: int
    last_hit_at: Optional[datetime] = None
    source: str
    source_message_id: Optional[int] = None
    # #60 — нормализованные триггеры для LLM-free fallback. Пусто = keyword path
    # никогда не отдаёт; semantic path всё ещё видит пару.
    keywords: List[str] = Field(default_factory=list)
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @field_validator("keywords", mode="before")
    @classmethod
    def _keywords_never_null(cls, value: Optional[List[str]]) -> List[str]:
        """Колонка nullable (pre-#60 = `NULL`), API — нет.

        `[]` — единственное написание «у пары нет триггеров», чтобы admin UI
        не различал null и empty.
        """
        return list(value or [])

    model_config = ConfigDict(from_attributes=True)



class UnansweredItem(BaseModel):
    """Строка очереди триажа #42.

    `question` — сообщение посетителя (не ответ и не текст ассистента), чтобы
    оператор видел, что реально спросили.
    """

    message_id: int
    session_id: str
    question: str
    answer: str
    confidence: Optional[float] = None
    created_at: Optional[datetime] = None
    occurrences: int = 1

