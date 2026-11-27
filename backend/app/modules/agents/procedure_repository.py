"""Репозиторий Procedure (#39): без commit/rollback."""

from __future__ import annotations

from typing import Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.models import Procedure


class ProcedureRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_agent(self, agent_id: str) -> Sequence[Procedure]:
        result = await self._session.execute(
            select(Procedure)
            .where(Procedure.agent_id == agent_id)
            .order_by(Procedure.created_at.asc(), Procedure.id.asc())
        )
        return result.scalars().all()

    async def get_for_agent(
        self, agent_id: str, proc_id: str
    ) -> Optional[Procedure]:
        return await self._session.scalar(
            select(Procedure).where(
                Procedure.id == proc_id, Procedure.agent_id == agent_id
            )
        )

    async def create(self, procedure: Procedure) -> Procedure:
        """Сохранить новую процедуру; flush — чтобы был id до ответа API."""
        self._session.add(procedure)
        await self._session.flush()
        return procedure

    async def delete(self, procedure: Procedure) -> None:
        await self._session.delete(procedure)

    async def refresh(self, procedure: Procedure) -> None:
        await self._session.refresh(procedure)
