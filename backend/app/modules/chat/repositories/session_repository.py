"""Репозиторий ChatSession: без commit/rollback.

Commit остаётся у сценария (prepare → persist → stream: соединение не
удерживается на время LLM).
"""

from __future__ import annotations

from typing import Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatSession


class ChatSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, entity: object) -> None:
        self._session.add(entity)

    async def flush(self) -> None:
        await self._session.flush()

    async def refresh(self, entity: object) -> None:
        await self._session.refresh(entity)

    async def get_by_id(self, session_pk: str) -> Optional[ChatSession]:
        result = await self._session.execute(
            select(ChatSession).where(ChatSession.id == session_pk)
        )
        return result.scalar_one_or_none()

    async def find_by_agent_and_public_id(
        self, agent_id: str, public_session_id: str
    ) -> Optional[ChatSession]:
        return await self._session.scalar(
            select(ChatSession)
            .where(
                ChatSession.agent_id == agent_id,
                ChatSession.session_id == public_session_id,
            )
            .order_by(ChatSession.created_at.desc(), ChatSession.id.desc())
        )

    async def list_by_agent(
        self,
        agent_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[ChatSession]:
        result = await self._session.execute(
            select(ChatSession)
            .where(ChatSession.agent_id == agent_id)
            .order_by(ChatSession.updated_at.desc().nullslast(), ChatSession.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return result.scalars().all()
