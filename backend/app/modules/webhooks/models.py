import uuid

from sqlalchemy import Column, String, DateTime, Integer, Text, Boolean, ForeignKey, JSON, Index
from sqlalchemy.sql import func

from app.core.database import Base


class Webhook(Base):
    """Исходящий webhook best-effort: одна попытка, таймаут 5 с, только лог."""

    __tablename__ = "webhooks"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    agent_id = Column(String(50), ForeignKey("agents.id"), nullable=False, index=True)
    url = Column(String(1000), nullable=False)
    # Точные имена событий из SPEC.md C5.
    events = Column(JSON, nullable=False, default=list)
    enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class WebhookDelivery(Base):
    """Одна исходящая доставка webhook в транзакции домена (#47).

    Chat/lead/indexing только INSERT сюда; планировщик дренирует очередь.
    `payload` — сериализованное тело байт-в-байт для одинаковой подписи на ретраях.
    """

    __tablename__ = "webhook_deliveries"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    agent_id = Column(String(50), ForeignKey("agents.id"), nullable=False, index=True)
    event = Column(String(50), nullable=False, index=True)
    payload = Column(Text, nullable=False)
    # pending | delivered | failed
    status = Column(String(20), nullable=False, default="pending", index=True)
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, nullable=True)
    next_attempt_at = Column(DateTime(timezone=True), nullable=True)
    delivered_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_webhook_deliveries_status_created", "status", "created_at"),
    )