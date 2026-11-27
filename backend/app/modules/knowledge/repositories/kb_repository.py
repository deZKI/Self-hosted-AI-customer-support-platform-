"""Репозиторий KnowledgeBase: только сущности модуля Knowledge, без commit/rollback."""

from __future__ import annotations

from typing import Optional, Sequence

from sqlalchemy import delete as sa_delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge.models import KnowledgeBase, KbChunk, KbDocument, QaItem


class KnowledgeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, kb: KnowledgeBase) -> KnowledgeBase:
        """Создать KB; flush — чтобы был id до ensure_collection."""
        self._session.add(kb)
        await self._session.flush()
        return kb

    async def delete(self, kb: KnowledgeBase) -> None:
        await self._session.delete(kb)

    async def refresh(self, entity: object) -> None:
        await self._session.refresh(entity)

    async def list_by_workspace(self, workspace_id: int) -> Sequence[KnowledgeBase]:
        result = await self._session.execute(
            select(KnowledgeBase)
            .where(KnowledgeBase.workspace_id == workspace_id)
            .order_by(KnowledgeBase.created_at, KnowledgeBase.id)
        )
        return result.scalars().all()

    async def get_in_workspace(
        self, kb_id: str, workspace_id: int
    ) -> Optional[KnowledgeBase]:
        return await self._session.scalar(
            select(KnowledgeBase).where(
                KnowledgeBase.id == kb_id,
                KnowledgeBase.workspace_id == workspace_id,
            )
        )

    async def get_by_id(self, kb_id: str) -> Optional[KnowledgeBase]:
        return await self._session.scalar(
            select(KnowledgeBase).where(KnowledgeBase.id == kb_id)
        )

    async def get_name_status(self, kb_id: str) -> Optional[tuple[str, str]]:
        row = (
            await self._session.execute(
                select(KnowledgeBase.name, KnowledgeBase.status).where(
                    KnowledgeBase.id == kb_id
                )
            )
        ).first()
        if not row:
            return None
        return row[0], str(row[1])

    # --- каскад жизненного цикла KB (свои таблицы) ---

    async def delete_chunks_for_kb(self, kb_id: str) -> None:
        await self._session.execute(sa_delete(KbChunk).where(KbChunk.kb_id == kb_id))

    async def delete_documents_for_kb(self, kb_id: str) -> None:
        await self._session.execute(
            sa_delete(KbDocument).where(KbDocument.kb_id == kb_id)
        )

    async def delete_qa_for_kb(self, kb_id: str) -> None:
        await self._session.execute(sa_delete(QaItem).where(QaItem.kb_id == kb_id))
