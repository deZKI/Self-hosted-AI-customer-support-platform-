"""Публичный сервис пользователей (Admin)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.users.models import AdminUser
from app.modules.users.repository import UserRepository


@dataclass(frozen=True, slots=True)
class AdminPrincipal:
    """Публичное представление администратора (без ORM и секретов)."""

    id: int
    email: str
    name: str
    role: str
    workspace_id: Optional[int]
    is_active: bool


def principal_from_user(user: AdminUser) -> AdminPrincipal:
    return AdminPrincipal(
        id=int(user.id),
        email=str(user.email),
        name=str(user.name),
        role=str(user.role),
        workspace_id=user.workspace_id,
        is_active=bool(user.is_active),
    )


class UserService:
    """Сценарии AdminUser. Репозиторий — внутренняя деталь."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repo = UserRepository(session)

    def to_principal(self, user: AdminUser) -> AdminPrincipal:
        return principal_from_user(user)

    async def get_by_id(self, admin_id: int) -> Optional[AdminPrincipal]:
        user = await self._repo.get_by_id(admin_id)
        return principal_from_user(user) if user else None

    async def get_by_email(self, email: str) -> Optional[AdminPrincipal]:
        user = await self._repo.get_by_email(email)
        return principal_from_user(user) if user else None

    async def get_password_hash_by_email(self, email: str) -> Optional[str]:
        """Хеш пароля для проверки в AuthService (секрет не в Principal)."""
        user = await self._repo.get_by_email(email)
        return None if user is None else str(user.hashed_password)

    async def get_row_by_id(self, admin_id: int) -> Optional[AdminUser]:
        """ORM только для сценариев внутри users/auth при записи."""
        return await self._repo.get_by_id(admin_id)

    async def get_row_by_email(self, email: str) -> Optional[AdminUser]:
        return await self._repo.get_by_email(email)

    async def count_all(self) -> int:
        return await self._repo.count_all()

    async def list_by_workspace(self, workspace_id: int) -> Sequence[AdminPrincipal]:
        rows = await self._repo.list_by_workspace(workspace_id)
        return [principal_from_user(row) for row in rows]

    async def get_in_workspace(
        self, admin_id: int, workspace_id: int
    ) -> Optional[AdminPrincipal]:
        user = await self._repo.get_in_workspace(admin_id, workspace_id)
        return principal_from_user(user) if user else None

    async def list_rows_by_workspace(self, workspace_id: int) -> Sequence[AdminUser]:
        """ORM-строки для auth (мутации в общей сессии)."""
        return await self._repo.list_by_workspace(workspace_id)

    async def get_row_in_workspace(
        self, admin_id: int, workspace_id: int
    ) -> Optional[AdminUser]:
        return await self._repo.get_in_workspace(admin_id, workspace_id)

    def add_row(self, user: AdminUser) -> None:
        self._repo.add(user)

    async def flush(self) -> None:
        await self._repo.flush()

    async def refresh_row(self, user: AdminUser) -> None:
        await self._repo.refresh(user)

    async def delete_row(self, user: AdminUser) -> None:
        await self._repo.delete(user)
