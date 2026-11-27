"""ORM: чат-сессия."""

from __future__ import annotations

import uuid

from sqlalchemy import (
    Column,
    String,
    DateTime,
    Integer,
    ForeignKey,
    Index,
    text,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.core.database import Base


class ChatSession(Base):
    """Модель чат-сессии"""

    __tablename__ = "chat_sessions"

    id = Column(
        String(50), primary_key=True, default=lambda: f"sess_{uuid.uuid4().hex[:12]}"
    )
    agent_id = Column(String(50), ForeignKey("agents.id"), nullable=False, index=True)

    # Идентификатор сессии
    session_id = Column(
        String(100), nullable=False, index=True
    )
    locale = Column(String(10), nullable=True, default="ru-RU")

    # Данные посетителя
    # #46: подписанная identity — `<email>:<hmac hex>` (254 + ':' + 64 <= 319),
    # колонка должна вместить email, не только старый случайный id.
    visitor_id = Column(String(320), nullable=True, index=True)  # Идентификатор посетителя
    visitor_ip = Column(String(50), nullable=True)  # IP посетителя
    visitor_user_agent = Column(String(500), nullable=True)  # User-Agent / браузер посетителя
    visitor_country = Column(String(50), nullable=True)  # Страна посетителя
    visitor_region = Column(String(50), nullable=True)  # Регион/область посетителя
    visitor_city = Column(String(50), nullable=True)  # Город посетителя

    # Статус: active, taken_over, resolved, closed, paused (спам)
    status = Column(String(20), nullable=False, default="active", index=True)
    # #75 — кто закрыл: `visitor` при End chat в виджете, NULL при idle-sweep /
    # закрытии оператором. Только информация: reopen оператора работает на closed.
    closed_by = Column(String(20), nullable=True)
    # Кто должен отвечать: "ai" или "human". Ответ оператора ставит mode="human"
    # без смены `status` — «человек ответил, бот ещё доступен» (#43).
    mode = Column(String(10), nullable=False, default="ai")
    # Время первого сообщения человека; NULL — бот ответил на всё сам.
    human_replied_at = Column(DateTime(timezone=True), nullable=True)
    # Заполнено при отправке lead-формы из сессии (#41). Метаданные prechat/offline
    # виджета — НИКОГДА не в промпте модели (test_prechat_isolation.py).
    contact_email = Column(String(255), nullable=True)
    contact_name = Column(String(100), nullable=True)
    # Защита идемпотентности письма с транскриптом при закрытии (#41).
    transcript_sent_at = Column(DateTime(timezone=True), nullable=True)
    # Активная процедура и указатель шага (#39).
    active_procedure_id = Column(String(36), nullable=True)
    procedure_step = Column(Integer, default=0)
    # Асинхронная классификация (#45): ~30 мин после тишины в сессии.
    topic = Column(String(100), nullable=True)
    sentiment = Column(String(20), nullable=True)
    outcome = Column(String(20), nullable=True)
    # Сколько ходов в сессии получили ответ ИИ (сэмплинг спама, #44).
    ai_turn_count = Column(Integer, default=0)

    # Статистика
    message_count = Column(Integer, default=0)
    total_tokens = Column(Integer, default=0)

    # Временные метки
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Связи
    agent = relationship("Agent", back_populates="chat_sessions")
    messages = relationship(
        "ChatMessage", back_populates="session", cascade="all, delete-orphan"
    )
    attachments = relationship(
        "ChatAttachment", back_populates="session", cascade="all, delete-orphan"
    )

    # Индексы
    __table_args__ = (
        Index(
            "uq_chat_sessions_active_session",
            "agent_id",
            "session_id",
            unique=True,
            postgresql_where=text("status != 'closed'"),
        ),
        Index("ix_chat_sessions_agent_session", "agent_id", "session_id"),
        Index("ix_chat_sessions_updated", "updated_at"),
    )

