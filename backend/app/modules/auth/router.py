import asyncio
import hashlib
import logging

from app.core.logging import safe_error_message
from typing import Deque, Optional

from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel
from sqlalchemy import select, func, delete
from app.core.database import get_db
from app.modules.users.models import AdminUser
from app.modules.workspaces.models import Workspace, WorkspaceQuota
from app.modules.agents.models import AgentMember
from app.modules.auth.service import (
    AuthService,
    AuthError,
    TokenExpiredError,
    TokenInvalidError,
    AdminNotFoundError,
    AdminDeactivatedError,
)
from app.i18n.core import get_locale_from_request, _

import time
from collections import defaultdict, deque

router = APIRouter()
security = HTTPBearer(auto_error=False)
logger = logging.getLogger(__name__)

# In-memory лимитер логина (fallback без Redis)
_login_attempt_history: dict[str, Deque[float]] = defaultdict(deque)

# Два счётчика (Redis и memory): по IP клиента и по email. Только IP сбрасывается
# сменой `X-Forwarded-For`; ключ аккаунта делает это бессмысленным.
LOGIN_IP_KEY_PREFIX = "login:ip:"
LOGIN_ACCOUNT_KEY_PREFIX = "login:acct:"

def login_account_key(email: str) -> str:
    """Ключ rate limit для email (hash, без адреса в Redis)."""
    digest = hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()
    return f"{LOGIN_ACCOUNT_KEY_PREFIX}{digest}"

def _check_login_rate_limit(
    key: str, max_attempts: int, window_seconds: int
) -> tuple[bool, int]:
    """In-memory sliding window. Returns (allowed, retry_after_seconds).

    Read-only намеренно: запись — у `_record_login_failure`. Раньше append здесь
    списывал *успешный* логин с лимита brute-force.
    """
    from app.middleware.rate_limit import count_memory_sliding_window

    count = count_memory_sliding_window(
        _login_attempt_history, key, window_seconds=window_seconds
    )
    if count < max_attempts:
        return True, 0

    history = _login_attempt_history.get(key)
    oldest = history[0] if history else time.time()
    retry_after = int(window_seconds - (time.time() - oldest)) + 1
    return False, max(retry_after, 1)

def _record_login_failure(key: str) -> None:
    """Списать одну неудачную попытку логина на `key`."""
    from app.middleware.rate_limit import record_memory_sliding_window

    record_memory_sliding_window(_login_attempt_history, key)

async def _login_keys_over_limit(
    keys: list[str], max_attempts: int, window_seconds: int
) -> tuple[bool, int]:
    """Превышен ли лимит хотя бы у одного из `keys`? Ничего не записывает."""
    from app.middleware.rate_limit import count_redis_sliding_window
    from app.integrations.redis.service import get_redis

    try:
        redis_svc = await get_redis()
    except Exception as exc:  # pragma: no cover - get_redis is a dict lookup
        logger.warning("Лимитер логина: нет Redis (%s); используется memory", safe_error_message(exc))
        redis_svc = None

    if redis_svc is not None:
        try:
            for key in keys:
                count = await count_redis_sliding_window(
                    redis_svc, key, window_seconds
                )
                if count >= max_attempts:
                    return False, window_seconds
            return True, 0
        except Exception as exc:
            # Ошибка Redis — fallback на in-memory лимитер.
            logger.warning("Лимитер логина: ошибка Redis (%s); используется memory", safe_error_message(exc))

    for key in keys:
        allowed, retry_after = _check_login_rate_limit(
            key, max_attempts, window_seconds
        )
        if not allowed:
            return False, retry_after
    return True, 0

async def _record_login_failure_everywhere(keys: list[str], window_seconds: int) -> None:
    """Одна неудачная попытка на каждый key; сначала Redis, fallback — memory."""
    from app.middleware.rate_limit import record_redis_sliding_window
    from app.integrations.redis.service import get_redis

    recorded_in_redis = False
    try:
        redis_svc = await get_redis()
    except Exception:
        redis_svc = None

    if redis_svc is not None:
        try:
            for key in keys:
                await record_redis_sliding_window(redis_svc, key, window_seconds)
            recorded_in_redis = True
        except Exception as exc:
            logger.warning("Лимитер логина: ошибка Redis при записи (%s)", safe_error_message(exc))

    if not recorded_in_redis:
        for key in keys:
            _record_login_failure(key)


# Блокировка: параллельный bootstrap не создаст несколько super_admin
_bootstrap_lock = asyncio.Lock()


class LoginRequest(BaseModel):
    email: str
    password: str


class RegisterRequest(BaseModel):
    email: str
    password: str
    name: str


class CreateAdminRequest(BaseModel):
    email: str
    password: str
    name: str
    role: str = "admin"


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    admin: dict


class AdminResponse(BaseModel):
    id: int
    email: str
    name: str
    role: str


class AdminUserOut(BaseModel):
    id: int
    email: str
    name: str
    is_active: bool
    role: str


class UpdateAdminRequest(BaseModel):
    email: Optional[str] = None
    name: Optional[str] = None
    password: Optional[str] = None
    is_active: Optional[bool] = None
    role: Optional[str] = None

class ChangePasswordRequest(BaseModel):
    """Смена своего пароля (страница настроек)."""

    current_password: str
    new_password: str


class RegistrationSettingsResponse(BaseModel):
    public_registration_enabled: bool
    bootstrap_required: bool


class RegistrationSettingsUpdate(BaseModel):
    public_registration_enabled: bool


async def get_current_admin(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> AdminUser:
    locale = get_locale_from_request(request)

    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_("Not logged in", locale=locale),
            headers={"WWW-Authenticate": "Bearer"},
        )

    auth_service = AuthService(db)
    try:
        admin = await auth_service.get_current_admin(credentials.credentials)
    except TokenExpiredError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_("Session expired, please log in again", locale=locale),
            headers={"WWW-Authenticate": "Bearer"},
        )
    except TokenInvalidError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_("Invalid credentials", locale=locale),
            headers={"WWW-Authenticate": "Bearer"},
        )
    except AdminNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_("User not found", locale=locale),
            headers={"WWW-Authenticate": "Bearer"},
        )
    except AdminDeactivatedError:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_("Account has been deactivated", locale=locale),
        )

    return admin


VALID_ADMIN_ROLES = {"super_admin", "admin", "support"}


def require_super_admin(current_admin: AdminUser):
    if current_admin.role != "super_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only super administrators can manage users",
        )


async def require_admin_or_super_admin(
    current_admin: AdminUser = Depends(get_current_admin),
) -> AdminUser:
    if current_admin.role not in ("super_admin", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions",
        )
    return current_admin


async def require_chat_operator(
    current_admin: AdminUser = Depends(get_current_admin),
) -> AdminUser:
    if current_admin.role not in ("super_admin", "admin", "support"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions",
        )
    return current_admin


def validate_admin_role(role: str):
    if role not in VALID_ADMIN_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid role",
        )

@router.post("/register", response_model=LoginResponse)
async def register(
    request: Request, req: RegisterRequest, db: AsyncSession = Depends(get_db)
):
    locale = get_locale_from_request(request)
    auth_service = AuthService(db)

    async with _bootstrap_lock:
        admin_count_result = await db.execute(select(func.count(AdminUser.id)))
        admin_count = admin_count_result.scalar() or 0

        # Первый super_admin только без auth; дальше — через /api/admin/users.
        if admin_count > 0:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=_("System already has an administrator", locale=locale),
            )

        result = await db.execute(select(AdminUser).where(AdminUser.email == req.email))
        existing_admin = result.scalar_one_or_none()

        if existing_admin:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=_("Email already registered", locale=locale),
            )

        if len(req.password) < 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=_("Password too short", locale=locale),
            )

        # Дефолтный workspace и квота для первого админа
        workspace = Workspace(
            name="Default Workspace",
            owner_email=req.email,
        )
        db.add(workspace)
        await db.flush()

        quota = WorkspaceQuota(workspace_id=workspace.id)
        db.add(quota)
        await db.flush()

        admin = await auth_service.create_admin(
            email=req.email,
            password=req.password,
            name=req.name,
            role="super_admin",
            workspace_id=workspace.id,
        )

    access_token = auth_service.create_access_token(data={"sub": str(admin.id)})

    return LoginResponse(
        access_token=access_token,
        token_type="bearer",
        admin={
            "id": admin.id,
            "email": admin.email,
            "name": admin.name,
            "role": admin.role,
        },
    )


@router.get("/registration-settings", response_model=RegistrationSettingsResponse)
async def get_registration_settings(db: AsyncSession = Depends(get_db)):
    admin_count_result = await db.execute(select(func.count(AdminUser.id)))
    admin_count = admin_count_result.scalar() or 0

    return RegistrationSettingsResponse(
        public_registration_enabled=False,
        bootstrap_required=admin_count == 0,
    )


@router.patch("/registration-settings", response_model=RegistrationSettingsResponse)
async def update_registration_settings(
    req: RegistrationSettingsUpdate,
    current_admin: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_admin)

    admin_count_result = await db.execute(select(func.count(AdminUser.id)))
    admin_count = admin_count_result.scalar() or 0

    return RegistrationSettingsResponse(
        public_registration_enabled=False,
        bootstrap_required=admin_count == 0,
    )


@router.post("/users", response_model=AdminResponse)
async def create_admin_user(
    request: Request,
    req: CreateAdminRequest,
    current_admin: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_admin)
    validate_admin_role(req.role)
    locale = get_locale_from_request(request)
    auth_service = AuthService(db)

    if not current_admin.workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current admin has no workspace assigned",
        )

    result = await db.execute(select(AdminUser).where(AdminUser.email == req.email))
    existing_admin = result.scalar_one_or_none()

    if existing_admin:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_("Email already registered", locale=locale),
        )

    if len(req.password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_("Password too short", locale=locale),
        )

    admin = await auth_service.create_admin(
        email=req.email,
        password=req.password,
        name=req.name,
        role=req.role,
        workspace_id=current_admin.workspace_id,
    )

    return AdminResponse(
        id=admin.id, email=admin.email, name=admin.name, role=admin.role
    )


@router.get("/users", response_model=list[AdminUserOut])
async def list_admin_users(
    current_admin: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_admin)
    if not current_admin.workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current admin has no workspace assigned",
        )
    result = await db.execute(
        select(AdminUser)
        .where(AdminUser.workspace_id == current_admin.workspace_id)
        .order_by(AdminUser.id.asc())
    )
    return result.scalars().all()


@router.patch("/users/{admin_id}", response_model=AdminUserOut)
async def update_admin_user(
    admin_id: int,
    req: UpdateAdminRequest,
    current_admin: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_admin)
    if not current_admin.workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current admin has no workspace assigned",
        )
    result = await db.execute(
        select(AdminUser).where(
            AdminUser.id == admin_id,
            AdminUser.workspace_id == current_admin.workspace_id,
        )
    )
    admin = result.scalar_one_or_none()

    if not admin:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Admin user not found in your workspace",
        )

    if req.email and req.email != admin.email:
        existing = await db.execute(
            select(AdminUser).where(AdminUser.email == req.email)
        )
        if existing.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered",
            )
        admin.email = req.email

    if req.name is not None:
        admin.name = req.name

    if req.password:
        if len(req.password) < 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Password too short"
            )
        admin.hashed_password = AuthService.hash_password(req.password)

    if req.role is not None:
        validate_admin_role(req.role)
        if admin.id == current_admin.id and req.role != "super_admin":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="You cannot remove your own super admin role",
            )
        # Понижение super_admin: удалить все AgentMember (доступ по workspace).
        # К агентам — заново через /agents/{id}/members.
        if admin.role == "super_admin" and req.role != "super_admin":
            await db.execute(
                delete(AgentMember).where(AgentMember.admin_user_id == admin.id)
            )
        admin.role = req.role

    if req.is_active is not None:
        if admin.id == current_admin.id and req.is_active is False:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="You cannot disable yourself",
            )
        admin.is_active = req.is_active

    await db.commit()
    await db.refresh(admin)
    return admin


@router.delete("/users/{admin_id}")
async def delete_admin_user(
    admin_id: int,
    current_admin: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_admin)
    if admin_id == current_admin.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot delete yourself"
        )

    if not current_admin.workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current admin has no workspace assigned",
        )

    result = await db.execute(
        select(AdminUser).where(
            AdminUser.id == admin_id,
            AdminUser.workspace_id == current_admin.workspace_id,
        )
    )
    admin = result.scalar_one_or_none()

    if not admin:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Admin user not found in your workspace",
        )

    await db.delete(admin)
    await db.commit()
    return {"ok": True}


@router.post("/login", response_model=LoginResponse)
async def login(
    request: Request, req: LoginRequest, db: AsyncSession = Depends(get_db)
):
    from app.middleware.rate_limit import get_request_client_ip

    locale = get_locale_from_request(request)
    from app.core.config import settings as cfg

    max_attempts = cfg.login_rate_limit_max_attempts
    window_seconds = cfg.login_rate_limit_window_seconds
    ip = get_request_client_ip(request)
    attempt_keys = [f"{LOGIN_IP_KEY_PREFIX}{ip}", login_account_key(req.email)]

    def _too_many(retry_after: int) -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=_("Too many login attempts. Please try again later.", locale=locale),
            headers={"Retry-After": str(retry_after)},
        )

    # Проверка лимита ДО auth; запись только при провале. Иначе успешный login
    # тратил лимит, а IP сбрасывался через `X-Forwarded-For`.
    allowed, retry_after = await _login_keys_over_limit(
        attempt_keys, max_attempts, window_seconds
    )
    if not allowed:
        raise _too_many(retry_after)

    auth_service = AuthService(db)

    try:
        admin = await auth_service.authenticate_admin(
            email=req.email, password=req.password
        )
    except AdminDeactivatedError:
        # Сюда только после совпадения пароля — не oracle существования аккаунта.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_("Account has been deactivated", locale=locale),
        )
    except AuthError:
        # Один текст и статус для «нет аккаунта» и «неверный пароль» — иначе oracle.
        await _record_login_failure_everywhere(attempt_keys, window_seconds)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_("Invalid email or password", locale=locale),
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token = auth_service.create_access_token(data={"sub": str(admin.id)})

    return LoginResponse(
        access_token=access_token,
        admin={
            "id": admin.id,
            "email": admin.email,
            "name": admin.name,
            "role": admin.role,
        },
    )


@router.get("/me", response_model=AdminResponse)
async def get_me(current_admin: AdminUser = Depends(get_current_admin)):
    return AdminResponse(
        id=current_admin.id,
        email=current_admin.email,
        name=current_admin.name,
        role=current_admin.role,
    )

@router.post("/me/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_own_password(
    req: ChangePasswordRequest,
    request: Request,
    current_admin: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Смена своего пароля (страница настроек аккаунта).

    Отдельно от `PATCH /users/{admin_id}` (только super-admin, пароль опционален).
    """
    # SPA шлёт Accept-Language — UI получает перевод. API без locale — исторический EN (en_US msgids).
    declared_locale = get_locale_from_request(request) if (
        request.query_params.get("locale") or request.headers.get("accept-language")
    ) else None

    def _detail(msgid: str) -> str:
        return _(msgid, locale=declared_locale) if declared_locale else msgid

    if not AuthService.verify_password(req.current_password, current_admin.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_detail("Current password is incorrect"),
        )

    if len(req.new_password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_detail("Password too short"),
        )

    current_admin.hashed_password = AuthService.hash_password(req.new_password)
    await db.commit()
    return None
