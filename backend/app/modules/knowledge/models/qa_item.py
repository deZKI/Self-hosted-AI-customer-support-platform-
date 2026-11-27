"""ORM: кураторские Q&A-пары KB."""

from __future__ import annotations

import uuid

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.sql import func

from app.core.database import Base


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
