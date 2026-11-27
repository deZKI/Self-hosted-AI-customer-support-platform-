"""Репозиторий ChatSession: без commit/rollback.

Commit остаётся у сценария (prepare → persist → stream: соединение не
удерживается на время LLM).
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional, Sequence

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatSession
from app.modules.chat.services.outcome_classifier import classify_candidates_query


class ChatSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, entity: ChatSession) -> ChatSession:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def refresh(self, entity: ChatSession) -> None:
        await self._session.refresh(entity)

    async def delete(self, entity: ChatSession) -> None:
        await self._session.delete(entity)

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

    async def list_expired_for_agent(
        self, agent_id: str, *, cutoff: datetime
    ) -> Sequence[ChatSession]:
        result = await self._session.execute(
            select(ChatSession).where(
                and_(
                    ChatSession.agent_id == agent_id,
                    or_(
                        ChatSession.updated_at < cutoff,
                        and_(
                            ChatSession.updated_at.is_(None),
                            ChatSession.created_at < cutoff,
                        ),
                    ),
                )
            )
        )
        return result.scalars().all()

    async def list_by_statuses(
        self, statuses: Sequence[str]
    ) -> Sequence[ChatSession]:
        result = await self._session.execute(
            select(ChatSession).where(ChatSession.status.in_(list(statuses)))
        )
        return result.scalars().all()

    async def list_ids_for_agent(self, agent_id: str) -> list[str]:
        result = await self._session.execute(
            select(ChatSession.id).where(ChatSession.agent_id == agent_id)
        )
        return [row[0] for row in result.all()]

    async def delete_for_agent(self, agent_id: str) -> None:
        await self._session.execute(
            delete(ChatSession).where(ChatSession.agent_id == agent_id)
        )

    async def list_classify_candidates(
        self, *, cutoff: datetime, limit: int
    ) -> Sequence[ChatSession]:
        result = await self._session.execute(
            classify_candidates_query(cutoff, limit)
        )
        return result.scalars().all()

    async def find_active_by_agent_and_public_id(
        self, agent_id: str, public_session_id: str
    ) -> Optional[ChatSession]:
        """Активная (не closed) сессия по публичному id агента."""
        result = await self._session.execute(
            select(ChatSession)
            .where(
                ChatSession.agent_id == agent_id,
                ChatSession.session_id == public_session_id,
                ChatSession.status != "closed",
            )
            .order_by(ChatSession.created_at.desc(), ChatSession.id.desc())
        )
        return result.scalars().first()

    async def resolve_public(self, public_session_id: str) -> Optional[ChatSession]:
        """Публичная сессия: предпочитаем незакрытую, затем свежую."""
        from sqlalchemy import case

        result = await self._session.execute(
            select(ChatSession)
            .where(ChatSession.session_id == public_session_id)
            .order_by(
                case((ChatSession.status == "closed", 1), else_=0),
                ChatSession.created_at.desc(),
                ChatSession.id.desc(),
            )
        )
        return result.scalars().first()

