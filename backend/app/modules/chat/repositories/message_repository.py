"""Репозиторий ChatMessage: без commit/rollback."""

from __future__ import annotations

from typing import Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatMessage


class ChatMessageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, entity: object) -> None:
        self._session.add(entity)

    async def flush(self) -> None:
        await self._session.flush()

    async def refresh(self, entity: object) -> None:
        await self._session.refresh(entity)

    async def get_by_id(self, message_id: int) -> Optional[ChatMessage]:
        return await self._session.get(ChatMessage, message_id)

    async def list_for_session(
        self, session_pk: str, *, ascending: bool = True
    ) -> Sequence[ChatMessage]:
        order = (
            (ChatMessage.created_at.asc(), ChatMessage.id.asc())
            if ascending
            else (ChatMessage.created_at.desc(), ChatMessage.id.desc())
        )
        result = await self._session.execute(
            select(ChatMessage)
            .where(ChatMessage.session_id == session_pk)
            .order_by(*order)
        )
        return result.scalars().all()
