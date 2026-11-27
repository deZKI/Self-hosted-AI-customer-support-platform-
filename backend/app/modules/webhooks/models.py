import uuid

from sqlalchemy import Column, String, DateTime, Integer, Text, Boolean, ForeignKey, JSON, Index
from sqlalchemy.sql import func

from app.core.database import Base


class Webhook(Base):
    """A best-effort outbound webhook. One attempt, 5s timeout, logged only."""

    __tablename__ = "webhooks"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    agent_id = Column(String(50), ForeignKey("agents.id"), nullable=False, index=True)
    url = Column(String(1000), nullable=False)
    # Exact event names from SPEC.md C5.
    events = Column(JSON, nullable=False, default=list)
    enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class WebhookDelivery(Base):
    """One queued outbound webhook, written in the domain's own transaction (#47).

    The chat request (or the lead write, or the indexing commit) only ever
    INSERTs here; the scheduler drains the queue. `payload` holds the serialised
    body verbatim so every retry signs byte-identical JSON.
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

