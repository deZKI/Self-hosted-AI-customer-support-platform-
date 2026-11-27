"""ORM: вложение чата."""

from __future__ import annotations

import uuid

from sqlalchemy import (
    Column,
    String,
    DateTime,
    Integer,
    Text,
    ForeignKey,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.core.database import Base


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

