"""Репозиторий агентов: чтение/запись ORM без commit/rollback.

Транзакции остаются на уровне сценария (service / HTTP use-case).
Изоляция workspace — в методах списка и квоты, не в обход ACL deps.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional, Sequence

from sqlalchemy import delete, distinct, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.models import Agent, AgentMember, Procedure
from app.modules.chat.models import ChatSession
from app.modules.knowledge.models import KbDocument, KnowledgeBase, URLSource
from app.modules.users.models import AdminUser
from app.modules.workspaces.models import WorkspaceQuota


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

    # --- KB / счётчики для payload ---

    async def get_kb(self, kb_id: str) -> Optional[KnowledgeBase]:
        result = await self._session.execute(
            select(KnowledgeBase).where(KnowledgeBase.id == kb_id)
        )
        return result.scalar_one_or_none()

    async def get_kb_name_status(
        self, kb_id: str
    ) -> Optional[tuple[str, str]]:
        row = (
            await self._session.execute(
                select(KnowledgeBase.name, KnowledgeBase.status).where(
                    KnowledgeBase.id == kb_id
                )
            )
        ).first()
        if not row:
            return None
        return row[0], str(row[1])

    async def count_urls_for_kb(self, kb_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count(URLSource.id)).where(URLSource.kb_id == kb_id)
                )
            )
            or 0
        )

    async def count_files_for_kb(self, kb_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count(KbDocument.id)).where(
                        KbDocument.kb_id == kb_id,
                        ~KbDocument.filename.like("url\\_%", escape="\\"),
                    )
                )
            )
            or 0
        )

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
