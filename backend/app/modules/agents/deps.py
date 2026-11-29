"""Внедрение зависимостей, HTTP-контекст и проверки доступа к агенту."""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.urls import normalize_widget_origin
from app.core.database import get_db
from app.modules.agents.exceptions import (
    agent_deleted_gone,
    identity_mismatch_forbidden,
    widget_origin_forbidden,
)
from app.modules.agents.models import Agent
from app.modules.agents.repository import AgentRepository
from app.modules.users.exports.services import AdminPrincipal as AdminUser

logger = logging.getLogger(__name__)

security = HTTPBearer()


def _non_empty_str(value: Any) -> Optional[str]:
    """Trim строки или None для пустого/не-строки — не ``"   "``."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def normalize_request_origin(value: str) -> Optional[str]:
    raw_value = value.strip()
    if not raw_value:
        return None
    try:
        return normalize_widget_origin(raw_value)
    except ValueError:
        return None


def get_request_origin(request: Request) -> Optional[str]:
    origin = normalize_request_origin(request.headers.get("Origin", ""))
    if origin:
        return origin
    referer = request.headers.get("Referer", "")
    return normalize_request_origin(referer)


def enforce_widget_origin_whitelist(
    agent: Agent,
    request: Request,
    admin_user: Optional[AdminUser] = None,
) -> None:
    # Whitelist origin обходят только admin / super_admin (тест из дашборда).
    if admin_user and admin_user.role in ("super_admin", "admin"):
        return

    configured_origins = agent.allowed_widget_origins or []
    if not configured_origins:
        return

    allowed_origins = {
        origin for origin in configured_origins if isinstance(origin, str) and origin
    }
    if not allowed_origins:
        return

    request_origin = get_request_origin(request)
    if request_origin in allowed_origins:
        return

    logger.warning(
        "Заблокирован widget-запрос с origin %r для агента %s. Разрешённые origins: %s",
        request_origin,
        agent.id,
        sorted(allowed_origins),
        extra={"event": "widget.origin.blocked", "agent_id": agent.id},
    )
    raise widget_origin_forbidden()


def enforce_signed_visitor_identity(agent: Agent, visitor_id: Optional[str]) -> None:
    """#46 — отклонить identity, не сходящуюся с HMAC agent."""
    # Обратная зависимость agents→chat: только в runtime. На load модуля
    # chat.exports тянет agents.exports — module-level импорт дал бы цикл.
    from app.modules.chat.exports.services import verify_visitor_identity

    if verify_visitor_identity(agent, visitor_id):
        return
    logger.warning(
        "Подписанная идентичность посетителя отклонена agent_id=%s",
        agent.id,
        extra={"event": "visitor.identity.rejected", "agent_id": agent.id},
    )
    raise identity_mismatch_forbidden()


def require_bound_kb(agent: Agent) -> str:
    """Upload/URL/index требуют привязанной KB; авто-создания нет."""
    kb_id = getattr(agent, "kb_id", None)
    if not kb_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Agent has no knowledge base bound. Bind one first.",
        )
    return str(kb_id)


def ensure_agent_access(agent: Agent, current_user: AdminUser) -> None:
    if agent.is_deleted:
        raise agent_deleted_gone()
    if current_user.role == "super_admin":
        return
    if not any(
        member.admin_user_id == current_user.id
        for member in getattr(agent, "members", [])
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Agent access denied"
        )


async def require_agent_for_admin(
    db: AsyncSession,
    agent_id: str,
    current_user: AdminUser,
    include_deleted: bool = False,
    allowed_member_roles: tuple[str, ...] | None = None,
) -> Agent:
    """Загрузить агента и проверить доступ."""
    repo = AgentRepository(db)
    agent = await repo.get_by_id(agent_id)
    if not agent:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Agent {agent_id} not found"
        )
    if not include_deleted and agent.is_deleted:
        raise agent_deleted_gone()

    if current_user.role == "super_admin":
        if not current_user.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current admin has no workspace assigned",
            )
        if current_user.workspace_id != agent.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Agent not in your workspace",
            )
        return agent

    member = await repo.get_member(agent.id, current_user.id)
    if not member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Agent access denied"
        )

    if allowed_member_roles is not None and member.role not in allowed_member_roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient role for this agent",
        )

    return agent


async def require_agent_admin(
    db: AsyncSession,
    agent_id: str,
    current_user: AdminUser,
    include_deleted: bool = False,
) -> Agent:
    """Требовать admin агента или super_admin workspace."""
    return await require_agent_for_admin(
        db, agent_id, current_user, include_deleted, allowed_member_roles=("admin",)
    )


async def require_agent_operator(
    db: AsyncSession,
    agent_id: str,
    current_user: AdminUser,
    include_deleted: bool = False,
) -> Agent:
    """Оператор (admin/support) или super_admin workspace."""
    return await require_agent_for_admin(
        db,
        agent_id,
        current_user,
        include_deleted,
        allowed_member_roles=("admin", "support"),
    )


async def require_workspace_super_for_agent(
    db: AsyncSession,
    agent_id: str,
    current_user: AdminUser,
    include_deleted: bool = False,
) -> Agent:
    """Super_admin workspace для lifecycle агента."""
    repo = AgentRepository(db)
    agent = await repo.get_by_id(agent_id)
    if not agent:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Agent {agent_id} not found"
        )
    if not include_deleted and agent.is_deleted:
        raise agent_deleted_gone()

    if current_user.role != "super_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only workspace super admin can manage agents",
        )
    if current_user.workspace_id != agent.workspace_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Agent not in your workspace"
        )

    return agent


async def get_current_agent(
    agent_id: str,
    db: AsyncSession = Depends(get_db),
) -> Agent:
    """Текущий Agent по path-параметру."""
    agent = await AgentRepository(db).get_by_id(agent_id)
    if not agent or agent.is_deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Agent {agent_id} not found"
        )
    return agent
