"""ORM: URL-источник знаний."""

from __future__ import annotations

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    Enum as SQLEnum,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.core.database import Base


class URLSource(Base):
    """Модель URL-источника знаний."""

    __tablename__ = "url_sources"

    id = Column(Integer, primary_key=True, index=True)
    kb_id = Column(
        String(36), ForeignKey("knowledge_bases.id"), nullable=False, index=True
    )

    url = Column(String(1000), nullable=False, index=True)
    normalized_url = Column(String(1000), nullable=False, index=True)

    status = Column(
        SQLEnum("pending", "fetching", "success", "failed", name="url_status"),
        default="pending",
        index=True,
    )
    last_fetch_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)

    title = Column(String(500), nullable=True)
    content = Column(Text, nullable=True)
    content_hash = Column(String(64), nullable=True)

    fetch_metadata = Column(JSON, nullable=True)
    is_indexed = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    knowledge_base = relationship("KnowledgeBase", back_populates="url_sources")

    __table_args__ = (
        Index("ix_url_sources_kb_status", "kb_id", "status"),
        UniqueConstraint("kb_id", "normalized_url", name="uq_kb_normalized_url"),
    )
