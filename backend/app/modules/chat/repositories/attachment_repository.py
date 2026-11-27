"""Репозиторий ChatAttachment: без commit/rollback."""

from __future__ import annotations

from typing import Optional, Sequence

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatAttachment


class ChatAttachmentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, entity: ChatAttachment) -> ChatAttachment:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def refresh(self, entity: ChatAttachment) -> None:
        await self._session.refresh(entity)

    async def get_by_id(self, attachment_id: str) -> Optional[ChatAttachment]:
        result = await self._session.execute(
            select(ChatAttachment).where(ChatAttachment.id == attachment_id)
        )
        return result.scalar_one_or_none()

    async def list_for_turn(
        self, session_db_id: str, attachment_ids: Sequence[str]
    ) -> list[ChatAttachment]:
        """Вложения хода в scope сессии; порядок задаёт вызывающий."""
        wanted = [str(i) for i in attachment_ids if i]
        if not wanted:
            return []
        rows = (
            await self._session.execute(
                select(ChatAttachment).where(
                    ChatAttachment.id.in_(wanted),
                    ChatAttachment.session_id == session_db_id,
                )
            )
        ).scalars().all()
        by_id = {str(row.id): row for row in rows}
        return [by_id[i] for i in wanted if i in by_id]

    async def bind_to_message(
        self,
        session_db_id: str,
        attachment_ids: Sequence[str],
        message_id: int,
    ) -> int:
        """Привязать ещё не привязанные вложения сессии к user-сообщению."""
        wanted = [str(i) for i in attachment_ids if i]
        if not wanted:
            return 0
        result = await self._session.execute(
            update(ChatAttachment)
            .where(
                ChatAttachment.id.in_(wanted),
                ChatAttachment.session_id == session_db_id,
                ChatAttachment.message_id.is_(None),
            )
            .values(message_id=message_id)
        )
        return result.rowcount or 0

    async def count_for_session(self, session_db_id: str) -> int:
        result = await self._session.execute(
            select(func.count(ChatAttachment.id)).where(
                ChatAttachment.session_id == session_db_id
            )
        )
        return int(result.scalar() or 0)
