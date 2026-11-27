"""Репозиторий агентов: чтение/запись ORM без commit/rollback.

Транзакции остаются на уровне сценария (service / HTTP use-case).
Изоляция workspace — в методах списка и квоты, не в обход ACL deps.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional, Sequence

from sqlalchemy import delete, distinct, func, or_, select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.models import Agent, AgentMember, Procedure
from app.modules.chat.exports import ChatSession
from app.modules.users.exports import AdminUser
from app.modules.workspaces.exports import WorkspaceQuota


class AgentRepository:
    """Доступ к Agent, AgentMember, квоте workspace и связанным счётчикам."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # --- базовые операции сессии (без commit) ---

    def add(self, entity: object) -> None:
        self._session.add(entity)

    async def flush(self) -> None:
        await self._session.flush()

    async def refresh(self, entity: object) -> None:
        await self._session.refresh(entity)

    # --- Agent ---

    async def get_by_id(self, agent_id: str) -> Optional[Agent]:
        result = await self._session.execute(select(Agent).where(Agent.id == agent_id))
        return result.scalar_one_or_none()

    async def list_by_ids(self, agent_ids: Sequence[str]) -> Sequence[Agent]:
        if not agent_ids:
            return []
        result = await self._session.execute(
            select(Agent).where(Agent.id.in_(list(agent_ids)))
        )
        return result.scalars().all()

    async def list_for_workspace(
        self,
        workspace_id: str,
        *,
        now: Optional[datetime] = None,
    ) -> Sequence[Agent]:
        """Агенты workspace, ещё не прошедшие purge_after."""
        now = now or datetime.now(timezone.utc)
        result = await self._session.execute(
            select(Agent)
            .where(
                Agent.workspace_id == workspace_id,
                or_(Agent.purge_after.is_(None), Agent.purge_after > now),
            )
            .order_by(Agent.deleted_at, Agent.created_at, Agent.id)
        )
        return result.scalars().all()

    async def list_active_for_member(
        self,
        admin_user_id: int,
        *,
        now: Optional[datetime] = None,
    ) -> Sequence[Agent]:
        """Активные неудалённые агенты, где пользователь — член."""
        now = now or datetime.now(timezone.utc)
        result = await self._session.execute(
            select(Agent)
            .join(AgentMember)
            .where(
                AgentMember.admin_user_id == admin_user_id,
                Agent.is_active == True,  # noqa: E712
                Agent.deleted_at.is_(None),
                or_(Agent.purge_after.is_(None), Agent.purge_after > now),
            )
            .order_by(Agent.deleted_at, Agent.created_at, Agent.id)
        )
        return result.scalars().all()

    async def list_active_ids_in_workspace(self, workspace_id: int) -> Sequence[str]:
        result = await self._session.execute(
            select(Agent.id).where(
                Agent.workspace_id == workspace_id,
                Agent.deleted_at.is_(None),
            )
        )
        return [row[0] for row in result.all()]

    async def list_ids_in_workspace(self, workspace_id: int) -> Sequence[str]:
        """Все id агентов workspace, включая soft-deleted (scope visitor sweep)."""
        result = await self._session.execute(
            select(Agent.id).where(Agent.workspace_id == workspace_id)
        )
        return [row[0] for row in result.all()]

    async def list_member_agent_ids(self, admin_user_id: int) -> Sequence[str]:
        result = await self._session.execute(
            select(AgentMember.agent_id).where(
                AgentMember.admin_user_id == admin_user_id
            )
        )
        return result.scalars().all()

    async def count_active_in_workspace(self, workspace_id: str) -> int:
        result = await self._session.execute(
            select(func.count(Agent.id)).where(
                Agent.workspace_id == workspace_id,
                Agent.is_active == True,  # noqa: E712
                Agent.deleted_at.is_(None),
            )
        )
        return int(result.scalar() or 0)

    async def get_default_for_super_admin(self, workspace_id: str) -> Optional[Agent]:
        result = await self._session.execute(
            select(Agent)
            .where(
                Agent.is_active == True,  # noqa: E712
                Agent.deleted_at.is_(None),
                Agent.workspace_id == workspace_id,
            )
            .order_by(Agent.created_at)
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_default_for_admin_member(self, admin_user_id: int) -> Optional[Agent]:
        result = await self._session.execute(
            select(Agent)
            .join(AgentMember)
            .where(
                Agent.is_active == True,  # noqa: E712
                Agent.deleted_at.is_(None),
                AgentMember.admin_user_id == admin_user_id,
                AgentMember.role == "admin",
            )
            .order_by(Agent.created_at)
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_public_active(
        self, agent_id: Optional[str] = None
    ) -> Optional[Agent]:
        """Публичный config: активный агент по id или самый ранний активный."""
        query = select(Agent).where(Agent.is_active == True)  # noqa: E712
        if agent_id:
            query = query.where(Agent.id == agent_id)
        else:
            query = query.order_by(Agent.created_at).limit(1)
        result = await self._session.execute(query)
        return result.scalar_one_or_none()

    # --- квота ---

    async def get_quota(self, workspace_id: str) -> Optional[WorkspaceQuota]:
        result = await self._session.execute(
            select(WorkspaceQuota).where(WorkspaceQuota.workspace_id == workspace_id)
        )
        return result.scalar_one_or_none()

    async def get_or_create_quota(self, workspace_id: str) -> WorkspaceQuota:
        """Найти квоту или создать строку по умолчанию (только flush)."""
        quota = await self.get_quota(workspace_id)
        if quota:
            return quota
        quota = WorkspaceQuota(workspace_id=workspace_id)
        self.add(quota)
        await self.flush()
        return quota

    # --- члены ---

    async def get_member(
        self, agent_id: str, admin_user_id: int
    ) -> Optional[AgentMember]:
        result = await self._session.execute(
            select(AgentMember).where(
                AgentMember.agent_id == agent_id,
                AgentMember.admin_user_id == admin_user_id,
            )
        )
        return result.scalar_one_or_none()

    async def list_members_with_users(
        self, agent_id: str
    ) -> Sequence[tuple[AgentMember, AdminUser]]:
        result = await self._session.execute(
            select(AgentMember, AdminUser)
            .join(AdminUser, AdminUser.id == AgentMember.admin_user_id)
            .where(AgentMember.agent_id == agent_id)
            .order_by(AgentMember.id.asc())
        )
        return result.all()

    async def delete_member(self, agent_id: str, admin_user_id: int) -> None:
        await self._session.execute(
            delete(AgentMember).where(
                AgentMember.agent_id == agent_id,
                AgentMember.admin_user_id == admin_user_id,
            )
        )

    async def delete_all_memberships_for_admin(self, admin_user_id: int) -> None:
        """Снять все AgentMember при понижении super_admin."""
        await self._session.execute(
            delete(AgentMember).where(AgentMember.admin_user_id == admin_user_id)
        )

    async def get_user_by_email(self, email: str) -> Optional[AdminUser]:
        result = await self._session.execute(
            select(AdminUser).where(AdminUser.email == email)
        )
        return result.scalar_one_or_none()

    # --- привязка KB (колонка Agent.kb_id принадлежит агенту) ---

    async def find_bound_meta(
        self, kb_id: str
    ) -> Optional[tuple[str, str]]:
        """Живой агент, привязанный к KB: (id, name)."""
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

    async def find_binding_id(self, kb_id: str) -> Optional[str]:
        return await self._session.scalar(
            select(Agent.id)
            .where(Agent.kb_id == kb_id, Agent.deleted_at.is_(None))
            .limit(1)
        )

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

    async def unbind_all_from_kb(self, kb_id: str) -> int:
        result = await self._session.execute(
            sa_update(Agent).where(Agent.kb_id == kb_id).values(kb_id=None)
        )
        return int(result.rowcount or 0)

    async def map_bound_by_kb(
        self, kb_ids: Sequence[str]
    ) -> dict[str, dict[str, str]]:
        """Привязанный агент на KB одним запросом (без N+1)."""
        if not kb_ids:
            return {}
        result = await self._session.execute(
            select(Agent.id, Agent.name, Agent.kb_id).where(
                Agent.kb_id.in_(list(kb_ids)),
                Agent.deleted_at.is_(None),
            )
        )
        return {
            agent_kb_id: {"id": agent_id, "name": agent_name}
            for agent_id, agent_name, agent_kb_id in result.all()
            if agent_kb_id
        }

    async def count_active_sessions(self, agent_id: str) -> int:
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

    async def count_visitors(self, agent_id: str) -> int:
        """Distinct visitor_id; пустые/NULL не считаем человеком."""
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

    # --- процедуры ---

    async def find_first_enabled_procedure(
        self, agent_id: str
    ) -> Optional[Procedure]:
        result = await self._session.execute(
            select(Procedure)
            .where(Procedure.agent_id == agent_id, Procedure.enabled.is_(True))
            .order_by(Procedure.created_at.asc(), Procedure.id.asc())
            .limit(1)
        )
        return result.scalars().first()

    # --- планировщики / purge ---

    async def list_with_auto_fetch(self) -> Sequence[Agent]:
        result = await self._session.execute(
            select(Agent).where(Agent.enable_auto_fetch == True)  # noqa: E712
        )
        return result.scalars().all()

    async def list_all(self) -> Sequence[Agent]:
        result = await self._session.execute(select(Agent))
        return result.scalars().all()

    async def list_due_purge(self) -> Sequence[Agent]:
        result = await self._session.execute(
            select(Agent).where(Agent.purge_after.is_not(None))
        )
        return result.scalars().all()

    async def delete_members_for_agent(self, agent_id: str) -> None:
        await self._session.execute(
            delete(AgentMember).where(AgentMember.agent_id == agent_id)
        )

    async def delete_agent(self, agent: Agent) -> None:
        await self._session.delete(agent)
