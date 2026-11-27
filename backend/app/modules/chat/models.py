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
    Float,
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

class ChatAttachment(Base):
    """Файл, прикреплённый посетителем к ходу чата (#71).

    Байты на диске (``<CHAT_ATTACHMENTS_ROOT>/<session_id>/<id>_<safe filename>``);
    строка — метаданные и результат разбора. ``text_content`` — plain text документа
    для промпта, клиенту не отдаётся. Картинки только хранятся (без OCR), ``text_content`` NULL.
    """

    __tablename__ = "chat_attachments"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = Column(
        String(50), ForeignKey("chat_sessions.id"), nullable=False, index=True
    )
    # Без FK, как ``QaItem.source_message_id``: загрузка до хода, переживает
    # удаление сообщения при чистке истории. NULL — ещё не привязано к ходу.
    message_id = Column(Integer, nullable=True)
    # image | document (см. attachment_kind)
    kind = Column(String(20), nullable=False, default="document")
    filename = Column(String(500), nullable=False)
    mime = Column(String(255), nullable=True)
    size_bytes = Column(Integer, nullable=False, default=0)
    # uploaded | parsed | failed — этапы разбора
    status = Column(String(20), nullable=False, default="uploaded")
    text_content = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    session = relationship("ChatSession", back_populates="attachments")

class ReplyMacro(Base):
    """Сохранённый ответ для вставки в composer оператора (#74).

    Scope workspace, не agent: одни шаблоны на все агенты workspace.
    Лимиты 200/2500 в ``api.v1.schemas``; ``body`` — ``Text``, не урезается БД по байтам.
    """

    __tablename__ = "reply_macros"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace_id = Column(
        Integer, ForeignKey("workspaces.id"), nullable=False, index=True
    )
    name = Column(String(200), nullable=False)
    body = Column(Text, nullable=False)
    # NULL, если автор удалён; макрос остаётся property workspace, не исчезает с аккаунтом.
    created_by = Column(Integer, ForeignKey("admin_users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

