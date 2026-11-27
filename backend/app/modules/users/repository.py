"""Репозиторий AdminUser: без commit/rollback."""

from __future__ import annotations

from typing import Optional, Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.users.models import AdminUser


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, entity: object) -> None:
        self._session.add(entity)

    async def flush(self) -> None:
        await self._session.flush()

    async def refresh(self, entity: object) -> None:
        await self._session.refresh(entity)

    async def delete(self, entity: AdminUser) -> None:
        await self._session.delete(entity)

    async def get_by_id(self, admin_id: int) -> Optional[AdminUser]:
        result = await self._session.execute(
            select(AdminUser).where(AdminUser.id == admin_id)
        )
        return result.scalar_one_or_none()

    async def get_by_email(self, email: str) -> Optional[AdminUser]:
        result = await self._session.execute(
            select(AdminUser).where(AdminUser.email == email)
        )
        return result.scalar_one_or_none()

    async def count_all(self) -> int:
        result = await self._session.execute(select(func.count(AdminUser.id)))
        return int(result.scalar() or 0)

    async def list_by_workspace(self, workspace_id: int) -> Sequence[AdminUser]:
        result = await self._session.execute(
            select(AdminUser)
            .where(AdminUser.workspace_id == workspace_id)
            .order_by(AdminUser.id.asc())
        )
        return result.scalars().all()

    async def get_in_workspace(
        self, admin_id: int, workspace_id: int
    ) -> Optional[AdminUser]:
        result = await self._session.execute(
            select(AdminUser).where(
                AdminUser.id == admin_id,
                AdminUser.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none()
