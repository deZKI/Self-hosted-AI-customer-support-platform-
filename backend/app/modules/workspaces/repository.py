"""Репозиторий Workspace / WorkspaceQuota: без commit/rollback."""

from __future__ import annotations

from typing import Optional

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.workspaces.models import Workspace, WorkspaceQuota


class WorkspaceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, workspace_id: int) -> Optional[Workspace]:
        result = await self._session.execute(
            select(Workspace).where(Workspace.id == workspace_id)
        )
        return result.scalar_one_or_none()

    async def create_with_default_quota(
        self, *, name: str, owner_email: str
    ) -> Workspace:
        """Создать workspace и строку квоты (только flush)."""
        workspace = Workspace(name=name, owner_email=owner_email)
        self._session.add(workspace)
        await self._session.flush()
        self._session.add(WorkspaceQuota(workspace_id=workspace.id))
        await self._session.flush()
        return workspace

    async def get_quota(self, workspace_id: int) -> Optional[WorkspaceQuota]:
        result = await self._session.execute(
            select(WorkspaceQuota).where(WorkspaceQuota.workspace_id == workspace_id)
        )
        return result.scalar_one_or_none()

    async def delete_quota(self, workspace_id: int) -> None:
        await self._session.execute(
            delete(WorkspaceQuota).where(
                WorkspaceQuota.workspace_id == workspace_id
            )
        )

    async def delete_workspace(self, workspace_id: int) -> None:
        await self._session.execute(
            delete(Workspace).where(Workspace.id == workspace_id)
        )
