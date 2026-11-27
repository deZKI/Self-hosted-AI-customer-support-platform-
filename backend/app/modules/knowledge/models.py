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
    """规范化URL（去重用）"""
    url = url.strip().lower()
    # 移除末尾斜杠
    if url.endswith("/"):
        url = url[:-1]
    # 移除www前缀
    if url.startswith("https://www."):
        url = url.replace("https://www.", "https://", 1)
    elif url.startswith("http://www."):
        url = url.replace("http://www.", "http://", 1)
    return url


def compute_content_hash(content: str) -> str:
    """计算内容哈希（用于去重）"""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()

_WHITESPACE_RUN = re.compile(r"\s+")

def normalise_page_text(content: str | None) -> str:
    """Normalise fetched page text before hashing it (#47, diffed refetch).

    Conservative on purpose: every run of whitespace becomes one space and the
    trailing newline is dropped, so a CMS that re-wraps or re-indents a page does
    not trigger a full re-embed. Nothing else is touched — no case folding, no
    punctuation stripping, no line reordering — because two pages that differ in
    real text must never collide on the same hash.
    """
    return _WHITESPACE_RUN.sub(" ", str(content or "")).strip()

def compute_item_hash(content: str | None) -> str:
    """Stable hash of *normalised* page text, stored as ``KbDocument.item_hash``."""
    return hashlib.sha256(normalise_page_text(content).encode("utf-8")).hexdigest()


class URLSource(Base):
    """URL知识源模型"""

    __tablename__ = "url_sources"

    id = Column(Integer, primary_key=True, index=True)
    kb_id = Column(
        String(36), ForeignKey("knowledge_bases.id"), nullable=False, index=True
    )

    # URL信息
    url = Column(String(1000), nullable=False, index=True)
    normalized_url = Column(String(1000), nullable=False, index=True)  # 规范化后的URL

    # 抓取状态
    status = Column(
        SQLEnum("pending", "fetching", "success", "failed", name="url_status"),
        default="pending",
        index=True,
    )
    last_fetch_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)

    # 抓取内容
    title = Column(String(500), nullable=True)
    content = Column(Text, nullable=True)  # 清洗后的正文
    content_hash = Column(String(64), nullable=True)  # 用于去重

    # 元数据
    fetch_metadata = Column(
        JSON, nullable=True
    )  # etag, last_modified, content_length等
    is_indexed = Column(Boolean, nullable=False, default=False)  # 是否已训练
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # 关系
    knowledge_base = relationship("KnowledgeBase", back_populates="url_sources")

    # 索引和约束
    __table_args__ = (
        Index("ix_url_sources_kb_status", "kb_id", "status"),
        UniqueConstraint("kb_id", "normalized_url", name="uq_kb_normalized_url"),
    )

class KnowledgeBase(Base):
    """知识库表（每 agent 独立 KB）"""

    __tablename__ = "knowledge_bases"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace_id = Column(
        Integer, ForeignKey("workspaces.id"), nullable=False, index=True
    )
    name = Column(String(100), nullable=False)
    # Embedding config travels with the KB. The API key is stored
    # Fernet-encrypted via `core.encryption`.
    embedding_provider = Column(String(20), nullable=False, default="jina")
    embedding_api_key = Column(String(500), nullable=True)
    embedding_batch_size = Column(Integer, nullable=False, default=4)
    # Measured from the provider, never guessed from the model name.
    embedding_dimension = Column(Integer, nullable=True)
    embedding_model = Column(String(100), nullable=False, default="BAAI/bge-m3")
    embedding_base_url = Column(String(500), nullable=True)
    vector_backend = Column(String(20), nullable=False, default="qdrant")
    qdrant_collection = Column(String(50), unique=True, nullable=False, index=True)
    is_locked = Column(
        Boolean, nullable=False, default=False
    )  # 有 chunk 后锁定 embedding 配置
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
    """文档表"""

    __tablename__ = "kb_documents"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    kb_id = Column(
        String(36), ForeignKey("knowledge_bases.id"), nullable=False, index=True
    )
    # Provenance: which agent ingested this document (NULL = unknown / legacy).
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
    # sha256 of the *normalised* source text. A refetch that produces the same
    # hash re-uses the indexed chunks instead of re-embedding them.
    item_hash = Column(String(64), nullable=True)
    # Human-readable ingest phase shown to the operator while a two-phase upload
    # is still being worked on (`uploaded` -> `parsing` -> `chunking` ->
    # `embedding` -> `indexing` -> `done`/`failed`). Null on legacy rows.
    processing_stage = Column(String(20), nullable=True)
    file_size = Column(Integer, nullable=True)
    storage_path = Column(String(1000), nullable=True)
    # Metadata for document source info (e.g., URL for crawled pages)
    metadata_json = Column(JSON, nullable=True, default=None)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    knowledge_base = relationship("KnowledgeBase", back_populates="documents")
    chunks = relationship(
        "KbChunk", back_populates="document", cascade="all, delete-orphan"
    )

class KbChunk(Base):
    """Chunk 元数据表"""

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
    """A curated question/answer pair, embedded into a per-KB Q&A index.

    Deliberately not a `KbDocument`: a pair is retrieved against the raw visitor
    phrasing in its own collection, so a near-miss is not diluted by the rest of
    the site's chunks (#39).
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
    # Already normalised at write time; absent/empty means the pair is never
    # served by the keyword path (the semantic path still sees it).
    keywords = Column(JSON, nullable=True, default=None)
    # manual | revise | unanswered — provenance, so the UI can show how a pair
    # got here. Not an enum: a new provenance value must not need a migration.
    source = Column(String(20), nullable=False, default="manual")
    # ChatMessage.id this pair was written back from. No FK on purpose: deleting
    # a session must not cascade-delete a curated answer.
    source_message_id = Column(Integer, nullable=True)
    # sha256 of the embedded text; an unchanged pair is not re-embedded.
    embedding_hash = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("kb_id", "question", name="uq_qa_items_kb_question"),
    )

