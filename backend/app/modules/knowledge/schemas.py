"""Wire-схемы knowledge (request/response)."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.modules.agents.exports.services import AgentConfig
from app.modules.knowledge.entities import (
    FileItem,
    KbDetail,
    QaItemPayload,
    SourcesFileSummary,
    SourcesURLSummary,
    UnansweredItem,
    URLItem,
)
from app.common import validate_safe_ingest_url

EMBEDDING_PROVIDERS = ("jina", "siliconflow", "custom", "local")



class URLCreateRequest(BaseModel):
    """Создание URL-источников знаний"""

    urls: List[str] = Field(..., min_length=1, max_length=10, description="Список URL")

    @field_validator("urls")
    @classmethod
    def validate_urls(cls, urls: List[str]) -> List[str]:
        return [validate_safe_ingest_url(url) for url in urls]




class URLListResponse(BaseModel):
    """Ответ со списком URL"""

    urls: List[URLItem]
    total: int
    quota: Dict[str, int] = Field(..., description="Квота (used, max)")
    job_id: Optional[str] = Field(None, description="ID фоновой задачи fetch (автозапуск при новых URL)")
    auto_fetch_queued: bool = Field(False, description="Фоновый fetch уже поставлен в очередь")




class URLRefetchRequest(BaseModel):
    """Запрос повторного fetch URL"""

    url_ids: Optional[List[int]] = Field(
        None, max_length=500, description="ID URL для re-fetch (пусто = все)"
    )
    force: bool = Field(False, description="Принудительный re-fetch (игнорировать content hash)")




class URLRefetchResponse(BaseModel):
    """Ответ на повторный fetch"""

    job_id: str
    status: str
    message: str




class SiteCrawlRequest(BaseModel):
    """Запрос crawl сайта"""

    url: str = Field(..., max_length=2048, description="Стартовый URL")
    max_depth: int = Field(2, ge=1, le=5, description="Макс. глубина crawl")
    max_pages: int = Field(20, ge=1, le=500, description="Макс. число страниц")

    @field_validator("url")
    @classmethod
    def validate_url(cls, url: str) -> str:
        return validate_safe_ingest_url(url)




class SiteCrawlResponse(BaseModel):
    """Ответ crawl сайта"""

    job_id: str = Field(..., description="ID задачи")
    status: str = Field(..., description="Статус задачи")
    discovered: int = Field(..., description="Найдено страниц")
    created: int = Field(..., description="Добавлено URL")
    message: str = Field(..., description="Сообщение о статусе")




class FileListResponse(BaseModel):
    """Ответ со списком файлов"""

    files: List[FileItem]
    total: int
    quota: Dict[str, int] = Field(..., description="Квота (used, max)")




class FileUploadResponse(BaseModel):
    """Ответ загрузки файлов"""

    uploaded: int = Field(..., description="Успешно загружено")
    failed: int = Field(..., description="Ошибок")
    files: List[FileItem] = Field(default_factory=list, description="Список загруженных файлов")
    errors: List[str] = Field(default_factory=list, description="Ошибки")



class KbListResponse(BaseModel):
    """Ответ со списком knowledge base"""

    knowledge_bases: List[KbDetail] = Field(default_factory=list)
    total: int = 0



class _KbChunkShape(BaseModel):
    """Поля размера чанка в create и update payload"""

    chunk_size: int = Field(512, ge=128, le=2048)
    chunk_overlap: int = Field(64, ge=0, le=512)

    @field_validator("chunk_overlap")
    @classmethod
    def validate_chunk_overlap(cls, value: int, info) -> int:
        chunk_size = info.data.get("chunk_size")
        if chunk_size is not None and value >= chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        return value



class KbCreateRequest(_KbChunkShape):
    """Создать KB (probe провайдера валидирует ключ)"""

    name: str = Field(..., min_length=1, max_length=100)
    embedding_provider: Literal["jina", "siliconflow", "custom", "local"] = "jina"
    embedding_model: str = Field(..., min_length=1, max_length=100)
    embedding_base_url: Optional[str] = Field(None, max_length=500)
    # По умолчанию пусто: `local` без ключа (endpoint требует ключ у остальных).
    
    embedding_api_key: str = Field("", max_length=500)
    embedding_batch_size: int = Field(4, ge=1, le=64)



class KbUpdateRequest(BaseModel):
    """Обновить конфиг KB. Поля embedding → 409, если есть контент."""

    name: Optional[str] = Field(None, min_length=1, max_length=100)
    chunk_size: Optional[int] = Field(None, ge=128, le=2048)
    chunk_overlap: Optional[int] = Field(None, ge=0, le=512)
    embedding_provider: Optional[Literal["jina", "siliconflow", "custom", "local"]] = None
    embedding_model: Optional[str] = Field(None, min_length=1, max_length=100)
    embedding_base_url: Optional[str] = Field(None, max_length=500)
    embedding_api_key: Optional[str] = Field(None, min_length=1)



class KbResetRequest(BaseModel):
    """Сброс KB: новый embedding-конфиг и реиндекс всех документов"""

    embedding_provider: Literal["jina", "siliconflow", "custom", "local"] = "jina"
    embedding_model: str = Field(..., min_length=1, max_length=100)
    embedding_base_url: Optional[str] = Field(None, max_length=500)
    embedding_api_key: Optional[str] = Field(None, min_length=1)
    embedding_batch_size: Optional[int] = Field(None, ge=1, le=64)



class KbEmbeddingTestRequest(BaseModel):
    """Проверить embedding-провайдера без сохранения"""

    embedding_provider: Literal["jina", "siliconflow", "custom", "local"] = "jina"
    embedding_model: str = Field(..., min_length=1, max_length=100)
    embedding_base_url: Optional[str] = Field(None, max_length=500)
    # Как в create: без ключа probe только для `local`.
    embedding_api_key: str = Field("", max_length=500)



class KbEmbeddingTestResponse(BaseModel):
    """Результат probe embedding-провайдера"""

    success: bool
    dimension: Optional[int] = None
    message: str



class KbResetResponse(BaseModel):
    """Результат сброса: документы в очереди на реиндекс"""

    status: str
    kb_id: str
    requeued_documents: int = 0
    doc_ids: List[str] = Field(default_factory=list)



class KbDeleteResponse(BaseModel):
    """Ответ удаления KB"""

    deleted: bool = True



class KbBindRequest(BaseModel):
    """Привязать/отвязать KB к agent (`kb_id=null` — отвязка)"""

    kb_id: Optional[str] = None



class KbBindResponse(BaseModel):
    """Результат привязки: обновлённый agent и детали KB"""

    agent: "AgentConfig"
    knowledge_base: Optional[KbDetail] = None




# ========== Схемы управления индексом ==========


class IndexRebuildRequest(BaseModel):
    """Запрос rebuild индекса"""

    force: bool = Field(False, description="Принудительный rebuild")




class IndexRebuildResponse(BaseModel):
    """Ответ rebuild индекса"""

    job_id: str
    status: str
    message: str




class URLCancelResponse(BaseModel):
    """Ответ отмены URL-задачи"""

    cancelled: int
    task_ids: List[str]
    message: str



# ========== Схемы источников в scope KB ==========

class KbIndexStatusResponse(BaseModel):
    """Статус index-задачи для одной KB."""

    kb_id: str
    job_id: Optional[str] = None
    status: str
    result: Optional[Dict[str, Any]] = None




class SourcesSummaryResponse(BaseModel):
    """Ответ статистики источников знаний"""

    urls: SourcesURLSummary
    files: SourcesFileSummary
    has_pending: bool = Field(..., description="Есть ли незавершённый контент")



class QaItemListResponse(BaseModel):
    """`GET /knowledge-bases/{kb_id}/qa-items`."""

    items: List[QaItemPayload] = Field(default_factory=list)
    total: int = 0



class QaItemCreateRequest(BaseModel):
    """Создать пару. `question`/`answer` обязательны и не пустые."""

    question: str = Field(..., min_length=1)
    answer: str = Field(..., min_length=1)
    # #60 — нормализация и валидация на endpoint; один `keyword_fallback.normalize`, как у matcher.
    keywords: List[str] = Field(default_factory=list)

    @field_validator("question", "answer")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        text = (value or "").strip()
        if not text:
            raise ValueError("must not be blank")
        return text



class QaItemUpdateRequest(BaseModel):
    """Частичное обновление; пишутся только переданные поля."""

    question: Optional[str] = Field(None, min_length=1)
    answer: Optional[str] = Field(None, min_length=1)
    enabled: Optional[bool] = None
    # #60 — нет поля = keywords не трогаем, `[]` = очистить.
    keywords: Optional[List[str]] = None

    @field_validator("question", "answer")
    @classmethod
    def _not_blank(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        text = value.strip()
        if not text:
            raise ValueError("must not be blank")
        return text



class QaMatchRequest(BaseModel):
    """`POST .../qa-items:match` — тестер оператора."""

    message: str = Field(..., min_length=1)



class QaMatchResponse(BaseModel):
    """Что отдаст LLM-free keyword path на одно сообщение.

    При промахе `matched` — `None`, `score`/`matched_keywords` пусты:
    промах — обычный ответ, не ошибка.
    """

    matched: Optional[QaItemPayload] = None
    score: Optional[float] = None
    matched_keywords: List[str] = Field(default_factory=list)



class QaImportPair(BaseModel):
    """Одна строка bulk import (CSV/вставка)."""

    question: str = ""
    answer: str = ""



class QaImportRequest(BaseModel):
    """`POST /knowledge-bases/{kb_id}/qa-items:import`."""

    items: List[QaImportPair] = Field(default_factory=list)



class QaImportResponse(BaseModel):
    """Результат import: дубликаты и пустые строки пропускаются, не fatal."""

    created: int = 0
    skipped: int = 0



class ReviseAnswerRequest(BaseModel):
    """Коррекция оператора на последний ход сессии."""

    answer: str = Field(..., min_length=1)

    @field_validator("answer")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        text = (value or "").strip()
        if not text:
            raise ValueError("must not be blank")
        return text



class ReviseAnswerResponse(BaseModel):
    """`POST /admin/sessions/{session_id}/revise-answer`."""

    qa_item: QaItemPayload
    replaced: bool = False



class QaFromMessageResponse(BaseModel):
    """`POST /admin/qa/from-message/{message_id}` (#42 reuses it)."""

    qa_item: QaItemPayload



class UnansweredListResponse(BaseModel):
    """`GET /admin/sessions/unanswered`."""

    items: List[UnansweredItem] = Field(default_factory=list)
    total: int = 0


KbBindResponse.model_rebuild()
