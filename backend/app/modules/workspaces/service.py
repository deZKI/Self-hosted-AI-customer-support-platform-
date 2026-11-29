"""Публичный сервис workspace и квот."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.workspaces.entities import QuotaInfo
from app.modules.workspaces.models import Workspace, WorkspaceQuota
from app.modules.workspaces.repository import WorkspaceRepository


@dataclass(frozen=True, slots=True)
class WorkspaceInfo:
    """Публичное представление workspace."""

    id: int
    name: str
    owner_email: str


class WorkspaceService:
    """Сценарии Workspace / Quota. Репозиторий — внутренняя деталь."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repo = WorkspaceRepository(session)

    async def get_by_id(self, workspace_id: int) -> Optional[WorkspaceInfo]:
        row = await self._repo.get_by_id(workspace_id)
        if row is None:
            return None
        return WorkspaceInfo(
            id=int(row.id),
            name=str(row.name),
            owner_email=str(row.owner_email),
        )

    async def create_with_default_quota(
        self, *, name: str, owner_email: str
    ) -> WorkspaceInfo:
        row = await self._repo.create_with_default_quota(
            name=name, owner_email=owner_email
        )
        return WorkspaceInfo(
            id=int(row.id),
            name=str(row.name),
            owner_email=str(row.owner_email),
        )

    async def get_quota_row(self, workspace_id: int) -> Optional[WorkspaceQuota]:
        """ORM-квота для сценариев agents/knowledge в общей транзакции."""
        return await self._repo.get_quota(workspace_id)

    async def get_or_create_quota_row(self, workspace_id: int) -> WorkspaceQuota:
        existing = await self._repo.get_quota(workspace_id)
        if existing:
            return existing
        quota = WorkspaceQuota(workspace_id=workspace_id)
        self._session.add(quota)
        await self._session.flush()
        return quota

    async def delete_quota(self, workspace_id: int) -> None:
        await self._repo.delete_quota(workspace_id)

    async def delete_workspace(self, workspace_id: int) -> None:
        await self._repo.delete_workspace(workspace_id)

    def quota_info(
        self,
        quota: WorkspaceQuota,
        *,
        used_agents: int,
    ) -> QuotaInfo:
        return QuotaInfo(
            max_agents=quota.max_agents,
            max_urls=quota.max_urls,
            max_files=quota.max_qa_items,
            max_total_text_mb=quota.max_total_text_mb,
            used_agents=used_agents,
            used_urls=quota.used_urls,
            used_files=quota.used_qa_items,
            used_total_text_mb=quota.used_total_text_mb,
            remaining_urls=max(0, quota.max_urls - quota.used_urls),
            remaining_files=max(0, quota.max_qa_items - quota.used_qa_items),
        )
