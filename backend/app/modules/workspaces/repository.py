"""Репозиторий Workspace / WorkspaceQuota: без commit/rollback."""

from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.workspaces.models import Workspace, WorkspaceQuota


class WorkspaceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, entity: object) -> None:
        self._session.add(entity)

    async def flush(self) -> None:
        await self._session.flush()

    async def refresh(self, entity: object) -> None:
        await self._session.refresh(entity)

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
        self.add(workspace)
        await self.flush()
        self.add(WorkspaceQuota(workspace_id=workspace.id))
        await self.flush()
        return workspace

    async def get_quota(self, workspace_id: int) -> Optional[WorkspaceQuota]:
        result = await self._session.execute(
            select(WorkspaceQuota).where(WorkspaceQuota.workspace_id == workspace_id)
        )
        return result.scalar_one_or_none()
