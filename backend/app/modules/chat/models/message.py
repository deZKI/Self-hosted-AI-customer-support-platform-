"""ORM: сообщение чата."""

from __future__ import annotations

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
    Float,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.core.database import Base


class ChatMessage(Base):
    """Модель сообщения чата"""

    __tablename__ = "chat_messages"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(
        String(50), ForeignKey("chat_sessions.id"), nullable=False, index=True
    )

    # Текст сообщения
    role = Column(
        SQLEnum("user", "assistant", "system", name="message_role"), nullable=False
    )
    content = Column(Text, nullable=False)

    # Отправитель (человек vs Agent)
    sender_type = Column(String(20), nullable=True)  # 'agent', 'human'
    sender_id = Column(String(50), nullable=True)

    # Качество ответа (#42). Nullable/default — без backfill: confidence 0..1
    # из retrieval; is_unanswered при fallback или пустом retrieval на реальный вопрос.
    confidence = Column(Float, nullable=True)
    is_unanswered = Column(Boolean, nullable=False, default=False)
    # Оценка (#41): -1 / 0 / +1, 0 — отзыв. На сообщении посетителя для контекста в транскрипте.
    rating = Column(Integer, nullable=True)
    # #60: источник ответа: `ai` (модель), `scripted` (keyword-пара). Не путать с
    # `ChatSession.mode` — кто *ожидается* отвечать.
    mode = Column(String(20), nullable=False, default="ai")
    # #60: что сматчило `scripted`: `keyword` или NULL. В транскрипте отличить
    # FAQ от apology оператора — оба `mode="scripted"`, ответ только у одного.
    matched_by = Column(String(20), nullable=True)

    # Источники цитирования
    sources = Column(
        JSON, nullable=True
    )  # [{"type": "url", "title": "...", "url": "...", "snippet": "..."}]

    # Использование токенов
    prompt_tokens = Column(Integer, nullable=True)
    completion_tokens = Column(Integer, nullable=True)

    # Временные метки
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Связи
    session = relationship("ChatSession", back_populates="messages")

    # Индексы
    __table_args__ = (
        Index("ix_chat_messages_session_created", "session_id", "created_at"),
    )

