"""ORM: чат-сессия."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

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

# Оси mode / status — инварианты строки сессии (#43).
AI_MODE = "ai"
HUMAN_MODE = "human"
DEFAULT_MODE = AI_MODE
NO_ANSWER_STATUSES = frozenset({"taken_over", "resolved", "closed", "paused"})
AFTER_HOURS = "after_hours"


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

    # --- поведение сессии (без БД / внешних API) ---------------------------------

    @property
    def effective_mode(self) -> str:
        """Эффективный mode (legacy NULL читается как ``ai``)."""
        mode = getattr(self, "mode", None)
        if mode in (AI_MODE, HUMAN_MODE):
            return mode
        return DEFAULT_MODE

    def should_ai_answer(self) -> bool:
        """True только при status == 'active' и mode == 'ai'."""
        if getattr(self, "status", None) != "active":
            return False
        return self.effective_mode == AI_MODE

    def no_answer_reason(self) -> Optional[str]:
        """Почему бот молчит — стабильный машинный токен (``None``, если отвечает)."""
        status = getattr(self, "status", None)
        if status in NO_ANSWER_STATUSES:
            return status
        if self.effective_mode == HUMAN_MODE:
            return "human"
        return None

    def set_mode(self, mode: str) -> None:
        """Назначить проверенный mode; иное — ошибка программирования."""
        if mode not in (AI_MODE, HUMAN_MODE):
            raise ValueError(f"invalid session mode: {mode!r}")
        self.mode = mode

    def mark_human_replied(self, now: Optional[datetime] = None) -> bool:
        """Проставить ``human_replied_at`` только при первом сообщении человека."""
        if getattr(self, "human_replied_at", None) is not None:
            return False
        self.human_replied_at = now or datetime.now(timezone.utc)
        return True

    def record_visitor_message(self) -> None:
        """+1 к счётчику сообщений (ход без ответа бота)."""
        self.message_count = (self.message_count or 0) + 1
        self.updated_at = func.now()

    def record_answered_exchange(self, *, total_tokens: int = 0) -> None:
        """User + assistant ход: +2 сообщения, +1 ai_turn, опционально токены."""
        self.message_count = (self.message_count or 0) + 2
        self.ai_turn_count = (getattr(self, "ai_turn_count", None) or 0) + 1
        if total_tokens:
            self.total_tokens = (self.total_tokens or 0) + total_tokens
        self.updated_at = func.now()


# Null-safe хелперы для API/тестов, где session может быть None.
def session_mode(session: Optional[ChatSession]) -> str:
    if session is None:
        return DEFAULT_MODE
    return session.effective_mode


def should_ai_answer(session: Optional[ChatSession]) -> bool:
    if session is None:
        return False
    return session.should_ai_answer()

