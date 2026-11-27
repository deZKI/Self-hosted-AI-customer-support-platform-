"""Репозиторий ReplyMacro (workspace-scoped): без commit/rollback."""

from __future__ import annotations

from typing import Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ReplyMacro


class MacroRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, entity: object) -> None:
        self._session.add(entity)

    async def flush(self) -> None:
        await self._session.flush()

    async def refresh(self, entity: object) -> None:
        await self._session.refresh(entity)

    async def delete(self, entity: ReplyMacro) -> None:
        await self._session.delete(entity)

    async def get_in_workspace(
        self, macro_id: str, workspace_id: int
    ) -> Optional[ReplyMacro]:
        return await self._session.scalar(
            select(ReplyMacro).where(
                ReplyMacro.id == macro_id,
                ReplyMacro.workspace_id == workspace_id,
            )
        )

    async def list_by_workspace(self, workspace_id: int) -> Sequence[ReplyMacro]:
        result = await self._session.execute(
            select(ReplyMacro)
            .where(ReplyMacro.workspace_id == workspace_id)
            .order_by(ReplyMacro.name, ReplyMacro.id)
        )
        return result.scalars().all()
