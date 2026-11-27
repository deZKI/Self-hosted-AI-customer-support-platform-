import hashlib
import re
import uuid

from sqlalchemy import (
    Column,
    String,
    DateTime,
    Integer,
    Text,
    Boolean,
    ForeignKey,
    JSON,
    Enum as SQLEnum,
    Index,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.core.database import Base

def normalize_url(url: str) -> str:
    """Нормализация URL (для дедупликации)"""
    url = url.strip().lower()
    # Убрать trailing slash
    if url.endswith("/"):
        url = url[:-1]
    # Убрать префикс www
    if url.startswith("https://www."):
        url = url.replace("https://www.", "https://", 1)
    elif url.startswith("http://www."):
        url = url.replace("http://www.", "http://", 1)
    return url


def compute_content_hash(content: str) -> str:
    """Хеш содержимого (для дедупликации)"""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()

_WHITESPACE_RUN = re.compile(r"\s+")

def normalise_page_text(content: str | None) -> str:
    """Нормализовать текст страницы перед хешем (#47, diffed refetch).

    Намеренно консервативно: пробелы → один пробел, хвостовой newline снят —
    CMS с переносами не вызывает полный re-embed. Без case fold, пунктуации и
    перестановки строк: разный реальный текст не должен дать один hash.
    """
    return _WHITESPACE_RUN.sub(" ", str(content or "")).strip()

def compute_item_hash(content: str | None) -> str:
    """Стабильный hash *нормализованного* текста страницы в ``KbDocument.item_hash``."""
    return hashlib.sha256(normalise_page_text(content).encode("utf-8")).hexdigest()


class URLSource(Base):
    """Модель URL-источника знаний"""

    __tablename__ = "url_sources"

    id = Column(Integer, primary_key=True, index=True)
    kb_id = Column(
        String(36), ForeignKey("knowledge_bases.id"), nullable=False, index=True
    )

    # Данные URL
    url = Column(String(1000), nullable=False, index=True)
    normalized_url = Column(String(1000), nullable=False, index=True)  # Нормализованный URL

    # Статус fetch
    status = Column(
        SQLEnum("pending", "fetching", "success", "failed", name="url_status"),
        default="pending",
        index=True,
    )
    last_fetch_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)

    # Содержимое после fetch
    title = Column(String(500), nullable=True)
    content = Column(Text, nullable=True)  # Очищенный текст
    content_hash = Column(String(64), nullable=True)  # Для дедупликации

    # Метаданные
    fetch_metadata = Column(
        JSON, nullable=True
    )  # etag, last_modified, content_length и т.п.
    is_indexed = Column(Boolean, nullable=False, default=False)  # Проиндексирован ли
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Связи
    knowledge_base = relationship("KnowledgeBase", back_populates="url_sources")

    # Индексы и ограничения
    __table_args__ = (
        Index("ix_url_sources_kb_status", "kb_id", "status"),
        UniqueConstraint("kb_id", "normalized_url", name="uq_kb_normalized_url"),
    )

class KnowledgeBase(Base):
    """Таблица KB (отдельная на agent)"""

    __tablename__ = "knowledge_bases"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace_id = Column(
        Integer, ForeignKey("workspaces.id"), nullable=False, index=True
    )
    name = Column(String(100), nullable=False)
    # Конфиг embedding с KB; ключ Fernet через `core.encryption`.
    embedding_provider = Column(String(20), nullable=False, default="jina")
    embedding_api_key = Column(String(500), nullable=True)
    embedding_batch_size = Column(Integer, nullable=False, default=4)
    # Измерено у провайдера, не по имени модели.
    embedding_dimension = Column(Integer, nullable=True)
    embedding_model = Column(String(100), nullable=False, default="BAAI/bge-m3")
    embedding_base_url = Column(String(500), nullable=True)
    vector_backend = Column(String(20), nullable=False, default="qdrant")
    qdrant_collection = Column(String(50), unique=True, nullable=False, index=True)
    is_locked = Column(
        Boolean, nullable=False, default=False
    )  # После появления chunk — зафиксировать embedding-конфиг
    chunk_size = Column(Integer, nullable=False, default=512)
    chunk_overlap = Column(Integer, nullable=False, default=64)
    status = Column(
        SQLEnum(
            "active",
            "resetting",
            "processing",
            "error",
            name="kb_status",
        ),
        default="active",
        nullable=False,
        index=True,
    )
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    documents = relationship(
        "KbDocument", back_populates="knowledge_base", cascade="all, delete-orphan"
    )
    url_sources = relationship(
        "URLSource", back_populates="knowledge_base", cascade="all, delete-orphan"
    )
    agent = relationship("Agent", back_populates="knowledge_base", uselist=False)

class KbDocument(Base):
    """Таблица документов"""

    __tablename__ = "kb_documents"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    kb_id = Column(
        String(36), ForeignKey("knowledge_bases.id"), nullable=False, index=True
    )
    # Provenance: кто ingest'ил (NULL = неизвестно / legacy).
    source_agent_id = Column(String(50), nullable=True, index=True)
    filename = Column(String(500), nullable=False)
    file_type = Column(String(20), nullable=True)
    status = Column(
        SQLEnum("pending", "processing", "ready", "error", name="kb_doc_status"),
        default="pending",
        index=True,
    )
    chunk_count = Column(Integer, default=0)
    error_message = Column(Text, nullable=True)
    # --- Ingestion bookkeeping (#47) --------------------------------------
    # sha256 *нормализованного* текста; тот же hash при refetch — reuse chunks без re-embed.
    item_hash = Column(String(64), nullable=True)
    # Фаза ingest для оператора при two-phase upload
    # (`uploaded` → … → `done`/`failed`). Null на legacy.
    processing_stage = Column(String(20), nullable=True)
    file_size = Column(Integer, nullable=True)
    storage_path = Column(String(1000), nullable=True)
    # metadata источника (например URL crawl)
    metadata_json = Column(JSON, nullable=True, default=None)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    knowledge_base = relationship("KnowledgeBase", back_populates="documents")
    chunks = relationship(
        "KbChunk", back_populates="document", cascade="all, delete-orphan"
    )

class KbChunk(Base):
    """Метаданные chunk"""

    __tablename__ = "kb_chunks"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    kb_id = Column(
        String(36), ForeignKey("knowledge_bases.id"), nullable=False, index=True
    )
    doc_id = Column(
        String(36), ForeignKey("kb_documents.id"), nullable=False, index=True
    )
    vector_id = Column(String(100), nullable=True, index=True)  # Qdrant point id
    chunk_index = Column(Integer, nullable=False)
    content_hash = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    document = relationship("KbDocument", back_populates="chunks")

class QaItem(Base):
    """Кураторская пара вопрос/ответ в отдельном Q&A-индексе KB.

    Не `KbDocument`: поиск по сырой формулировке посетителя в своей collection,
    чтобы near-miss не размывался чанками сайта (#39).
    """

    __tablename__ = "qa_items"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    kb_id = Column(
        String(36), ForeignKey("knowledge_bases.id"), nullable=False, index=True
    )
    question = Column(Text, nullable=False)
    answer = Column(Text, nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)
    hits = Column(Integer, nullable=False, default=0)
    last_hit_at = Column(DateTime(timezone=True), nullable=True)
    # #60 — operator-curated trigger words for the LLM-free keyword matcher.
    # Нормализовано при записи; пусто — keyword-путь не отдаёт (semantic видит).
    keywords = Column(JSON, nullable=True, default=None)
    # manual | revise | unanswered — provenance для UI; не enum — без миграции на новое значение.
    source = Column(String(20), nullable=False, default="manual")
    # ChatMessage.id write-back; без FK — удаление сессии не каскадит ответ.
    source_message_id = Column(Integer, nullable=True)
    # sha256 embed-текста; без изменений — без повторного embed.
    embedding_hash = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("kb_id", "question", name="uq_qa_items_kb_question"),
    )

