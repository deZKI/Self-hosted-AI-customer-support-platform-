"""Репозиторий кураторских Q&A-пар: только QaItem / KnowledgeBase, без commit/rollback."""

from __future__ import annotations

from typing import Optional, Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge.models import KnowledgeBase, QaItem


class QaRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_item(self, item: QaItem) -> QaItem:
        """Создать пару; flush — чтобы был id до sync в Qdrant."""
        self._session.add(item)
        await self._session.flush()
        return item

    async def delete_item(self, item: QaItem) -> None:
        await self._session.delete(item)

    async def refresh(self, entity: object) -> None:
        await self._session.refresh(entity)

    async def get_item(self, qa_id: str) -> Optional[QaItem]:
        return await self._session.get(QaItem, qa_id)

    async def get_in_kb(self, kb_id: str, qa_id: str) -> Optional[QaItem]:
        return await self._session.scalar(
            select(QaItem).where(QaItem.id == qa_id, QaItem.kb_id == kb_id)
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

    async def count_in_kb(self, kb_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count(QaItem.id)).where(QaItem.kb_id == kb_id)
                )
            )
            or 0
        )

    async def list_page(
        self, kb_id: str, *, skip: int = 0, limit: int = 100
    ) -> Sequence[QaItem]:
        result = await self._session.execute(
            select(QaItem)
            .where(QaItem.kb_id == kb_id)
            .order_by(QaItem.created_at.desc(), QaItem.id.desc())
            .offset(skip)
            .limit(limit)
        )
        return result.scalars().all()

    async def find_by_question(
        self, kb_id: str, question: str
    ) -> Optional[QaItem]:
        return await self._session.scalar(
            select(QaItem).where(
                QaItem.kb_id == kb_id, QaItem.question == question
            )
        )

    async def find_id_by_question(
        self, kb_id: str, question: str
    ) -> Optional[str]:
        return await self._session.scalar(
            select(QaItem.id).where(
                QaItem.kb_id == kb_id, QaItem.question == question
            )
        )

    async def find_clash_id(
        self, kb_id: str, question: str, exclude_id: str
    ) -> Optional[str]:
        return await self._session.scalar(
            select(QaItem.id).where(
                QaItem.kb_id == kb_id,
                QaItem.question == question,
                QaItem.id != exclude_id,
            )
        )

    async def list_enabled(self, kb_id: str) -> Sequence[QaItem]:
        result = await self._session.execute(
            select(QaItem).where(
                QaItem.kb_id == kb_id, QaItem.enabled.is_(True)
            )
        )
        return result.scalars().all()
