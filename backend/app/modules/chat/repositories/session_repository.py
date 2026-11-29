"""Репозиторий ChatSession: без commit/rollback.

Commit остаётся у сценария (prepare → persist → stream: соединение не
удерживается на время LLM).
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional, Sequence

from sqlalchemy import and_, delete, distinct, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatSession


class ChatSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, entity: ChatSession) -> ChatSession:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def flush_session(self, entity: ChatSession) -> None:
        """Зафиксировать изменения сессии в текущей транзакции (без commit)."""
        self._session.add(entity)
        await self._session.flush()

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
        """Завершённые тихие сессии без outcome (тик классификатора)."""
        from app.modules.chat.services.outcome_classifier import CLASSIFIABLE_STATUSES

        result = await self._session.execute(
            select(ChatSession)
            .where(
                ChatSession.status.in_(CLASSIFIABLE_STATUSES),
                ChatSession.outcome.is_(None),
                or_(
                    ChatSession.updated_at <= cutoff,
                    (ChatSession.updated_at.is_(None))
                    & (ChatSession.created_at <= cutoff),
                ),
            )
            .order_by(ChatSession.created_at.asc())
            .limit(limit)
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

    async def find_open_by_agent_and_visitor(
        self, agent_id: str, visitor_id: str
    ) -> Optional[ChatSession]:
        """Свежая незакрытая сессия агента для visitor_id."""
        result = await self._session.execute(
            select(ChatSession)
            .where(
                ChatSession.agent_id == agent_id,
                ChatSession.visitor_id == visitor_id,
                ChatSession.status != "closed",
            )
            .order_by(ChatSession.created_at.desc(), ChatSession.id.desc())
            .limit(1)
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

    async def list_admin_filtered(
        self,
        *,
        agent_id: Optional[str] = None,
        agent_ids: Optional[Sequence[str]] = None,
        workspace_id: Optional[int] = None,
        status: Optional[str] = None,
        keyword: Optional[str] = None,
        low_confidence: bool = False,
        unanswered: bool = False,
        low_confidence_threshold: float = 0.5,
        skip: int = 0,
        limit: int = 50,
    ) -> tuple[Sequence[ChatSession], int]:
        """Список сессий для admin console с фильтрами качества.

        Скоуп: один ``agent_id``, список ``agent_ids`` (membership) или
        join по ``workspace_id``. Commit не выполняется.
        """
        from sqlalchemy import func

        from app.modules.agents.models import Agent
        from app.modules.chat.models import ChatMessage

        query = select(ChatSession)
        if agent_id:
            query = query.where(ChatSession.agent_id == agent_id)
        elif workspace_id is not None:
            query = query.join(Agent, Agent.id == ChatSession.agent_id).where(
                Agent.workspace_id == workspace_id
            )
        elif agent_ids is not None:
            query = query.where(
                ChatSession.agent_id.in_(list(agent_ids) or ["__none__"])
            )

        if status:
            query = query.where(ChatSession.status == status)
        if keyword:
            query = query.where(ChatSession.visitor_id.ilike(f"%{keyword}%"))

        if low_confidence:
            query = query.where(
                select(ChatMessage.id)
                .where(
                    ChatMessage.session_id == ChatSession.id,
                    ChatMessage.role == "assistant",
                    ChatMessage.confidence.isnot(None),
                    ChatMessage.confidence < low_confidence_threshold,
                )
                .exists()
            )
        if unanswered:
            query = query.where(
                select(ChatMessage.id)
                .where(
                    ChatMessage.session_id == ChatSession.id,
                    ChatMessage.role == "assistant",
                    ChatMessage.is_unanswered.is_(True),
                )
                .exists()
            )

        query = query.order_by(ChatSession.updated_at.desc().nulls_first())
        total = int(
            (
                await self._session.scalar(
                    select(func.count()).select_from(query.subquery())
                )
            )
            or 0
        )
        result = await self._session.execute(query.offset(skip).limit(limit))
        return result.scalars().all(), total

    async def count_active_for_agent(self, agent_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count(ChatSession.id)).where(
                        ChatSession.agent_id == agent_id,
                        ChatSession.status != "closed",
                    )
                )
            )
            or 0
        )

    async def count_visitors_for_agent(self, agent_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count(distinct(ChatSession.visitor_id))).where(
                        ChatSession.agent_id == agent_id,
                        ChatSession.visitor_id.isnot(None),
                        ChatSession.visitor_id != "",
                    )
                )
            )
            or 0
        )

