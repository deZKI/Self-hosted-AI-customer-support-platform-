"""Репозиторий лидов и связанных чтений сессий: без commit/rollback."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional, Sequence

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.models import (

    Agent,

    AgentMember,

)
from app.modules.chat.models import ChatSession
from app.modules.leads.models import Lead
from app.modules.users.exports.services import AdminPrincipal as AdminUser


class LeadRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, entity: object) -> None:
        self._session.add(entity)

    async def flush(self) -> None:
        await self._session.flush()

    async def refresh(self, entity: object) -> None:
        await self._session.refresh(entity)

    async def find_by_agent_and_public_session(
        self, agent_id: str, session_public_id: str
    ) -> Optional[Lead]:
        return await self._session.scalar(
            select(Lead)
            .where(
                Lead.agent_id == agent_id,
                Lead.session_id == session_public_id,
            )
            .order_by(Lead.created_at.asc().nulls_last(), Lead.id.asc())
        )

    async def find_chat_session(
        self, agent_id: str, session_public_id: str
    ) -> Optional[ChatSession]:
        return await self._session.scalar(
            select(ChatSession)
            .where(
                ChatSession.agent_id == agent_id,
                ChatSession.session_id == session_public_id,
            )
            .order_by(ChatSession.created_at.desc(), ChatSession.id.desc())
        )

    async def list_member_agent_ids(self, admin_user_id: int) -> Sequence[str]:
        result = await self._session.execute(
            select(AgentMember.agent_id).where(
                AgentMember.admin_user_id == admin_user_id
            )
        )
        return result.scalars().all()

    def _scoped_query(
        self,
        *,
        agent_id: Optional[str],
        workspace_id: Optional[int],
        member_agent_ids: Optional[Sequence[str]],
        contacted: Optional[bool],
    ):
        conditions = []
        if agent_id:
            conditions.append(Lead.agent_id == agent_id)
        elif workspace_id is not None:
            conditions.append(Agent.workspace_id == workspace_id)
        else:
            conditions.append(
                Lead.agent_id.in_(list(member_agent_ids) or ["__none__"])
            )
        if contacted is not None:
            conditions.append(Lead.contacted.is_(contacted))
        return (
            select(Lead)
            .join(Agent, Agent.id == Lead.agent_id)
            .where(*conditions)
        )

    async def list_for_operator(
        self,
        *,
        agent_id: Optional[str],
        workspace_id: Optional[int],
        member_agent_ids: Optional[Sequence[str]],
        contacted: Optional[bool],
        skip: int,
        limit: int,
    ) -> tuple[Sequence[Lead], int, int]:
        """Список + total + uncontacted с той же изоляцией, что у inbox."""
        base = self._scoped_query(
            agent_id=agent_id,
            workspace_id=workspace_id,
            member_agent_ids=member_agent_ids,
            contacted=contacted,
        )
        scoped = base.subquery()
        total = (
            await self._session.scalar(select(func.count()).select_from(scoped))
        ) or 0
        uncontacted = (
            await self._session.scalar(
                select(func.count())
                .select_from(scoped)
                .where(scoped.c.contacted.is_(False))
            )
        ) or 0
        rows = (
            await self._session.execute(
                base.order_by(
                    Lead.created_at.desc().nulls_last(), Lead.id.desc()
                )
                .offset(skip)
                .limit(limit)
            )
        ).scalars().all()
        return rows, int(total), int(uncontacted)

    async def get_visible_for_operator(
        self, lead_id: str, current_user: AdminUser, workspace_id: Optional[int]
    ) -> Optional[Lead]:
        query = (
            select(Lead)
            .join(Agent, Agent.id == Lead.agent_id)
            .where(Lead.id == lead_id)
        )
        if current_user.role == "super_admin":
            query = query.where(Agent.workspace_id == workspace_id)
        else:
            query = query.where(
                select(AgentMember.id)
                .where(
                    AgentMember.agent_id == Lead.agent_id,
                    AgentMember.admin_user_id == current_user.id,
                )
                .exists()
            )
        return await self._session.scalar(query)

    async def claim_transcript_sent(
        self, session_id: str, when: Optional[datetime] = None
    ) -> tuple[bool, Optional[datetime]]:
        """Атомарный claim: UPDATE WHERE transcript_sent_at IS NULL."""
        now = when or datetime.now(timezone.utc)
        result = await self._session.execute(
            update(ChatSession)
            .where(
                ChatSession.id == session_id,
                ChatSession.transcript_sent_at.is_(None),
            )
            .values(transcript_sent_at=now)
        )
        if result.rowcount == 1:
            return True, now
        stamped = await self._session.scalar(
            select(ChatSession.transcript_sent_at).where(
                ChatSession.id == session_id
            )
        )
        return False, stamped

    async def release_transcript_claim(self, session_id: str) -> None:
        await self._session.execute(
            update(ChatSession)
            .where(ChatSession.id == session_id)
            .values(transcript_sent_at=None)
        )
