import uuid

from sqlalchemy import Column, String, DateTime, Integer, Text, Boolean, ForeignKey
from sqlalchemy.sql import func

from app.core.database import Base


class Lead(Base):
    """Захваченный посетитель: offline-форма, prechat или trigger."""

    __tablename__ = "leads"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    agent_id = Column(String(50), ForeignKey("agents.id"), nullable=False, index=True)
    workspace_id = Column(Integer, ForeignKey("workspaces.id"), nullable=True, index=True)
    session_id = Column(String(50), nullable=True, index=True)
    name = Column(String(100), nullable=True)
    email = Column(String(255), nullable=True, index=True)
    phone = Column(String(50), nullable=True)
    message = Column(Text, nullable=True)
    # offline-form | prechat | trigger | manual
    source = Column(String(20), nullable=False, default="offline-form")
    # Страница отправки (#41). От посетителя, ограничена, не fetch'ится.
    page_url = Column(String(1000), nullable=True)
    # Триаж оператора: «связались» — ручной чекбокс, не workflow (#41).
    contacted = Column(Boolean, nullable=False, default=False)
    contacted_at = Column(DateTime(timezone=True), nullable=True)
    # Повторная отправка той же сессии обновляет строку, а не создаёт новую.
    updated_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())