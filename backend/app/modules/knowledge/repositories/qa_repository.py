"""Репозиторий кураторских Q&A-пар: без commit/rollback."""

from __future__ import annotations

from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge.models import KnowledgeBase, QaItem
from app.modules.workspaces.models import WorkspaceQuota


class QaRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_item(self, qa_id: str) -> Optional[QaItem]:
        return await self._session.get(QaItem, qa_id)

    async def get_kb(self, kb_id: str) -> Optional[KnowledgeBase]:
        return await self._session.scalar(
            select(KnowledgeBase).where(KnowledgeBase.id == kb_id)
        )

    async def get_quota(self, workspace_id: int) -> Optional[WorkspaceQuota]:
        return await self._session.scalar(
            select(WorkspaceQuota).where(
                WorkspaceQuota.workspace_id == workspace_id
            )
        )

    async def count_items_in_workspace(self, workspace_id: int) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count(QaItem.id))
                    .join(KnowledgeBase, KnowledgeBase.id == QaItem.kb_id)
                    .where(KnowledgeBase.workspace_id == workspace_id)
                )
            )
            or 0
        )
