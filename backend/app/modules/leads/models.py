import uuid

from sqlalchemy import Column, String, DateTime, Integer, Text, Boolean, ForeignKey
from sqlalchemy.sql import func

from app.core.database import Base


class Lead(Base):
    """A captured visitor, from an offline form, a prechat form or a trigger."""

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
    # The page the visitor submitted from (#41). Visitor-supplied and therefore
    # bounded, never fetched.
    page_url = Column(String(1000), nullable=True)
    # Operator triage: "contacted" is a manual checkbox, not a workflow (#41).
    contacted = Column(Boolean, nullable=False, default=False)
    contacted_at = Column(DateTime(timezone=True), nullable=True)
    # A second submit from the same session updates this row instead of
    # creating one, so the timestamp tracks the latest edit.
    updated_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

