"""Dependency Injection и общие проверки для HTTP-слоя Knowledge."""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.services.kb import KbService
from app.modules.users.exports.services import AdminPrincipal as AdminUser


def require_workspace(current_user: AdminUser) -> int:
    """Каждая операция KB — в границах workspace; без workspace — жёсткий 400."""
    workspace_id = getattr(current_user, "workspace_id", None)
    if not workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current admin has no workspace assigned",
        )
    return int(workspace_id)


async def load_kb_for_mutation(
    db: AsyncSession, kb_id: str, workspace_id: int
) -> KnowledgeBase:
    """KB для мутации; чужой workspace — 404."""
    kb = await KbService(session=db).get_knowledge_base(kb_id, workspace_id)
    if not kb:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Knowledge base not found"
        )
    return kb


async def load_kb_in_workspace(
    db: AsyncSession, kb_id: str, current_user: AdminUser
) -> KnowledgeBase:
    """Загрузить KB по id в workspace вызывающего; иначе 404."""
    workspace_id = require_workspace(current_user)
    return await load_kb_for_mutation(db, kb_id, workspace_id)
