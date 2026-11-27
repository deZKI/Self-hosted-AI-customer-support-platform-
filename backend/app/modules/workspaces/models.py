from sqlalchemy import Column, String, DateTime, Integer, ForeignKey, Float
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.core.database import Base


class Workspace(Base):
    """Модель рабочего пространства"""

    __tablename__ = "workspaces"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False, default="Default Workspace")
    owner_email = Column(String(255), unique=True, nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Связи
    agents = relationship(
        "Agent", back_populates="workspace", cascade="all, delete-orphan"
    )
    quotas = relationship("WorkspaceQuota", back_populates="workspace", uselist=False)
    admin_users = relationship("AdminUser", back_populates="workspace")

class WorkspaceQuota(Base):
    """Модель квоты рабочего пространства"""

    __tablename__ = "workspace_quotas"

    id = Column(Integer, primary_key=True, index=True)
    workspace_id = Column(
        Integer, ForeignKey("workspaces.id"), nullable=False, unique=True, index=True
    )

    # Квоты (защита хранилища/абьюза, не биллинг)
    max_agents = Column(Integer, default=10)
    max_urls = Column(Integer, default=500)
    max_qa_items = Column(Integer, default=100)
    max_total_text_mb = Column(Integer, default=20)  # Макс. объём текста, МБ

    # Текущее использование
    used_urls = Column(Integer, default=0)
    used_qa_items = Column(Integer, default=0)
    used_total_text_mb = Column(Float, default=0.0)

    # Временные метки
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Связи
    workspace = relationship("Workspace", back_populates="quotas")

