"""Репозиторий KB / документов / chunks / привязок агента: без commit/rollback."""

from __future__ import annotations

from typing import Optional, Sequence

from sqlalchemy import delete as sa_delete, func, select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.models import Agent
from app.modules.knowledge.models import KnowledgeBase, KbChunk, KbDocument, QaItem


class KnowledgeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, entity: object) -> None:
        self._session.add(entity)

    async def flush(self) -> None:
        await self._session.flush()

    async def refresh(self, entity: object) -> None:
        await self._session.refresh(entity)

    async def delete_entity(self, entity: object) -> None:
        await self._session.delete(entity)

    async def get(self, model, pk):
        return await self._session.get(model, pk)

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

    async def count_documents(self, kb_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count()).where(KbDocument.kb_id == kb_id)
                )
            )
            or 0
        )

    async def count_ready_documents(self, kb_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count()).where(
                        KbDocument.kb_id == kb_id,
                        KbDocument.status == "ready",
                    )
                )
            )
            or 0
        )

    async def count_chunks(self, kb_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count()).where(KbChunk.kb_id == kb_id)
                )
            )
            or 0
        )

    async def find_bound_agent_meta(
        self, kb_id: str
    ) -> Optional[tuple[str, str]]:
        row = (
            await self._session.execute(
                select(Agent.id, Agent.name)
                .where(Agent.kb_id == kb_id, Agent.deleted_at.is_(None))
                .limit(1)
            )
        ).first()
        if not row:
            return None
        return row[0], row[1]

    async def find_binding_agent_id(self, kb_id: str) -> Optional[str]:
        return await self._session.scalar(
            select(Agent.id)
            .where(Agent.kb_id == kb_id, Agent.deleted_at.is_(None))
            .limit(1)
        )

    async def delete_chunks_for_kb(self, kb_id: str) -> None:
        await self._session.execute(sa_delete(KbChunk).where(KbChunk.kb_id == kb_id))

    async def delete_documents_for_kb(self, kb_id: str) -> None:
        await self._session.execute(
            sa_delete(KbDocument).where(KbDocument.kb_id == kb_id)
        )

    async def delete_qa_for_kb(self, kb_id: str) -> None:
        await self._session.execute(sa_delete(QaItem).where(QaItem.kb_id == kb_id))

    async def list_enabled_qa(self, kb_id: str) -> Sequence[QaItem]:
        result = await self._session.execute(
            select(QaItem).where(QaItem.kb_id == kb_id, QaItem.enabled.is_(True))
        )
        return result.scalars().all()

    async def mark_documents_pending(self, kb_id: str) -> None:
        await self._session.execute(
            sa_update(KbDocument)
            .where(KbDocument.kb_id == kb_id)
            .values(status="pending", chunk_count=0, error_message=None)
        )

    async def list_document_ids(self, kb_id: str) -> list[str]:
        rows = await self._session.execute(
            select(KbDocument.id).where(KbDocument.kb_id == kb_id)
        )
        return [row[0] for row in rows.all()]

    async def clear_stale_bindings(
        self, kb_id: str, keep_agent_id: str
    ) -> None:
        """Сбросить kb_id у soft-deleted агентов, чтобы UNIQUE не блокировал rebind."""
        await self._session.execute(
            sa_update(Agent)
            .where(
                Agent.kb_id == kb_id,
                Agent.id != keep_agent_id,
                Agent.deleted_at.is_not(None),
            )
            .values(kb_id=None)
        )

    async def find_other_live_binding(
        self, kb_id: str, exclude_agent_id: str
    ) -> Optional[str]:
        return await self._session.scalar(
            select(Agent.id)
            .where(
                Agent.kb_id == kb_id,
                Agent.id != exclude_agent_id,
                Agent.deleted_at.is_(None),
            )
            .limit(1)
        )

    async def unbind_all_agents(self, kb_id: str) -> int:
        result = await self._session.execute(
            sa_update(Agent).where(Agent.kb_id == kb_id).values(kb_id=None)
        )
        return int(result.rowcount or 0)
