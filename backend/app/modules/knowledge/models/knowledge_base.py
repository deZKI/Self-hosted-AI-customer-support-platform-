"""ORM: база знаний."""

from __future__ import annotations

import uuid

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    Enum as SQLEnum,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.core.database import Base


class KnowledgeBase(Base):
    """Таблица KB (отдельная на agent)."""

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
