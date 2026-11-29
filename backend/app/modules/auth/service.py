from datetime import datetime, timedelta, timezone
from typing import Optional, Sequence

from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy.ext.asyncio import AsyncSession
import logging

from app.modules.users.exports.services import UserService
from app.modules.users.models import AdminUser
from app.modules.workspaces.exports.services import WorkspaceInfo, WorkspaceService
from app.core.config import settings

logger = logging.getLogger(__name__)

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


class AuthError(Exception):
    """Базовая ошибка аутентификации."""
    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


class TokenExpiredError(AuthError):
    """Срок действия токена истёк."""
    pass


class TokenInvalidError(AuthError):
    """Токен повреждён или подпись неверна."""
    pass


class AdminNotFoundError(AuthError):
    """Администратор не найден."""
    pass


class AdminDeactivatedError(AuthError):
    """Учётная запись администратора деактивирована."""
    pass


class AuthService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.users = UserService(db)
        self.workspaces = WorkspaceService(db)

    @staticmethod
    def verify_password(plain_password: str, hashed_password: str) -> bool:
        password_bytes = plain_password.encode("utf-8")[:72]
        return pwd_context.verify(
            password_bytes.decode("utf-8", errors="ignore"), hashed_password
        )

    @staticmethod
    def hash_password(password: str) -> str:
        password_bytes = password.encode("utf-8")[:72]
        return pwd_context.hash(password_bytes.decode("utf-8", errors="ignore"))

    def create_access_token(
        self, data: dict, expires_delta: Optional[timedelta] = None
    ) -> str:
        to_encode = data.copy()

        if expires_delta:
            expire = datetime.now(timezone.utc) + expires_delta
        else:
            expire = datetime.now(timezone.utc) + timedelta(
                minutes=settings.access_token_expire_minutes
            )

        to_encode.update({"exp": expire})
        encoded_jwt = jwt.encode(
            to_encode, settings.secret_key, algorithm=settings.algorithm
        )

        return encoded_jwt

    async def authenticate_admin(
        self, email: str, password: str
    ) -> AdminUser:
        admin = await self.users.get_row_by_email(email)

        if not admin:
            raise AdminNotFoundError("No account found with this email")

        if not self.verify_password(password, admin.hashed_password):
            raise AuthError("Incorrect password")

        if not admin.is_active:
            raise AdminDeactivatedError("Admin account is deactivated")

        return admin

    async def get_current_admin(self, token: str) -> AdminUser:
        from jose import ExpiredSignatureError

        try:
            payload = jwt.decode(
                token, settings.secret_key, algorithms=[settings.algorithm]
            )
            admin_id = payload.get("sub")

            if admin_id is None:
                raise TokenInvalidError("Token missing subject claim")

        except ExpiredSignatureError:
            raise TokenExpiredError("Token has expired")
        except JWTError:
            raise TokenInvalidError("Invalid token")

        admin = await self.users.get_row_by_id(int(admin_id))

        if admin is None:
            raise AdminNotFoundError("Admin user not found")
        if not admin.is_active:
            raise AdminDeactivatedError("Admin account is deactivated")

        return admin

    async def create_admin(
        self,
        email: str,
        password: str,
        name: str,
        role: str = "admin",
        workspace_id: int | None = None,
    ) -> AdminUser:
        admin = AdminUser(
            email=email,
            hashed_password=self.hash_password(password),
            name=name,
            role=role,
            is_active=True,
            workspace_id=workspace_id,
        )
        self.users.add_row(admin)
        await self.db.commit()
        await self.users.refresh_row(admin)
        return admin

    async def count_admins(self) -> int:
        return await self.users.count_all()

    async def get_by_email(self, email: str) -> Optional[AdminUser]:
        return await self.users.get_row_by_email(email)

    async def bootstrap_workspace(
        self, *, owner_email: str, name: str = "Default Workspace"
    ) -> WorkspaceInfo:
        """Создать default workspace+quota (flush); commit — у вызывающего сценария."""
        return await self.workspaces.create_with_default_quota(
            name=name, owner_email=owner_email
        )

    async def list_workspace_admins(
        self, workspace_id: int
    ) -> Sequence[AdminUser]:
        # ORM-строки нужны auth.router для мутаций в той же сессии.
        return await self.users.list_rows_by_workspace(workspace_id)

    async def get_admin_in_workspace(
        self, admin_id: int, workspace_id: int
    ) -> Optional[AdminUser]:
        return await self.users.get_row_in_workspace(admin_id, workspace_id)

    async def clear_agent_memberships(self, admin_user_id: int) -> None:
        # Публичный AgentService.delete_memberships_for_admin — без прямого repo.
        from app.modules.agents.exports.services import AgentService

        await AgentService(self.db).delete_memberships_for_admin(admin_user_id)

    async def delete_admin(self, admin: AdminUser) -> None:
        await self.users.delete_row(admin)
        await self.db.commit()

    async def save_admin(self, admin: AdminUser) -> AdminUser:
        await self.db.commit()
        await self.users.refresh_row(admin)
        return admin
