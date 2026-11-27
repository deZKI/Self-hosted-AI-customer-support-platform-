"""ORM: макрос ответа оператора."""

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
from sqlalchemy.sql import func

from app.core.database import Base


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

