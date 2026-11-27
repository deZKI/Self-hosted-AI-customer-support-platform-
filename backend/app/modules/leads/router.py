"""Захват лидов (#41): публичная форма виджета и список для оператора.

Write-маршрут **намеренно публичный** — отправка посетителя без ответа — те же
правила, что у chat: agent существует и live (paused/soft-deleted = как неизвестный),
whitelist origin виджета. Admin-токен не читается.

Маршруты `/admin/leads*` — agent-scope для участников, workspace-scope для super_admin:
лид чужого agent = 404 как отсутствующий.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.router import get_current_admin, require_chat_operator
from app.modules.agents.deps import (
    AGENT_PAUSED_DETAIL,
    enforce_widget_origin_whitelist,
    require_agent_for_admin,
)
from app.api.schemas import (
    LeadContactedRequest,
    LeadListResponse,
    LeadPayload,
    LeadSubmitRequest,
)
from app.core.database import get_db
from app.modules.users.models import AdminUser
from app.modules.agents.models import Agent, AgentMember
from app.modules.chat.models import ChatSession
from app.modules.leads.models import Lead
from app.modules.leads.service import SOURCE_OFFLINE_FORM, set_contacted, upsert_lead
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["leads"])


def serialize_lead(lead: Lead) -> LeadPayload:
    return LeadPayload(
        id=lead.id,
        agent_id=lead.agent_id,
        session_id=lead.session_id,
        name=lead.name,
        email=lead.email,
        phone=lead.phone,
        message=lead.message,
        source=lead.source or SOURCE_OFFLINE_FORM,
        page_url=lead.page_url,
        contacted=bool(lead.contacted),
        contacted_at=lead.contacted_at,
        created_at=lead.created_at,
        updated_at=lead.updated_at,
    )


def _require_workspace(current_user: AdminUser) -> int:
    workspace_id = getattr(current_user, "workspace_id", None)
    if not workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current admin has no workspace assigned",
        )
    return int(workspace_id)


@router.post("/leads", response_model=LeadPayload)
async def submit_lead(
    payload: LeadSubmitRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    """Сохранить данные посетителя. **Идемпотентно на сессию.**

    Повторный submit той же сессии обновляет строку, а не создаёт лид.
    Первый раз — 201; повтор — 200 с тем же телом: виджет отличает «сохранено»
    от «сохранено снова» без дубликата.
    """
    agent = await db.scalar(select(Agent).where(Agent.id == payload.agent_id))
    if agent is None or getattr(agent, "deleted_at", None):
        # Неизвестный и удалённый агент — один ответ 404; существование не подтверждаем.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found"
        )
    if not agent.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=AGENT_PAUSED_DETAIL
        )

    enforce_widget_origin_whitelist(agent, request)

    session: Optional[ChatSession] = None
    if payload.session_id:
        session = await db.scalar(
            select(ChatSession)
            .where(
                ChatSession.agent_id == agent.id,
                ChatSession.session_id == payload.session_id,
            )
            .order_by(ChatSession.created_at.desc(), ChatSession.id.desc())
        )
        # Публичный session_id не должен привязать лид к чужому диалогу; неизвестный — без связи.
        if session is None:
            logger.info(
                "Лид отправлен для агента %s с неизвестным session id %r",
                agent.id,
                payload.session_id,
            )

    lead, created = await upsert_lead(
        db,
        agent=agent,
        session=session,
        session_public_id=payload.session_id,
        name=payload.name,
        email=payload.email,
        message=payload.message,
        page_url=payload.page_url,
        source=payload.source,
    )
    response.status_code = (
        status.HTTP_201_CREATED if created else status.HTTP_200_OK
    )
    logger.info(
        "Лид %s для агента %s (session=%s, source=%s)",
        "создан" if created else "обновлён",
        agent.id,
        lead.session_id,
        lead.source,
        extra={"event": "lead.upserted", "agent_id": agent.id, "session_id": lead.session_id},
    )
    return serialize_lead(lead)


@router.get("/admin/leads", response_model=LeadListResponse)
async def list_leads(
    agent_id: Optional[str] = None,
    contacted: Optional[bool] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Список лидов оператора, сначала новые.

    Область как у `list_sessions`: `?agent_id=` через общий helper доступа;
    super_admin без фильтра — rollup workspace; остальные — только свои агенты.
    Без membership — пустой inbox, не весь workspace.
    """
    conditions = []
    if agent_id:
        await require_agent_for_admin(db, agent_id, current_user)
        conditions.append(Lead.agent_id == agent_id)
    elif current_user.role == "super_admin":
        conditions.append(Agent.workspace_id == _require_workspace(current_user))
    else:
        member_agent_ids = (
            await db.execute(
                select(AgentMember.agent_id).where(
                    AgentMember.admin_user_id == current_user.id
                )
            )
        ).scalars().all()
        conditions.append(Lead.agent_id.in_(member_agent_ids or ["__none__"]))
    if contacted is not None:
        conditions.append(Lead.contacted.is_(contacted))

    def _scoped(*extra):
        return (
            select(Lead)
            .join(Agent, Agent.id == Lead.agent_id)
            .where(*conditions, *extra)
        )

    scoped = _scoped().subquery()
    total = (await db.scalar(select(func.count()).select_from(scoped))) or 0
    # Сколько лидов ещё без контакта: COUNT из тех же строк, не отдельная колонка-счётчик.
    uncontacted = (
        await db.scalar(
            select(func.count())
            .select_from(scoped)
            .where(scoped.c.contacted.is_(False))
        )
    ) or 0

    rows = (
        await db.execute(
            _scoped()
            .order_by(Lead.created_at.desc().nulls_last(), Lead.id.desc())
            .offset(skip)
            .limit(limit)
        )
    ).scalars().all()

    return LeadListResponse(
        items=[serialize_lead(row) for row in rows],
        total=total,
        uncontacted=uncontacted,
    )


async def _load_lead(db: AsyncSession, lead_id: str, current_user: AdminUser) -> Lead:
    """Один лид, видимый только своему оператору.

    Не super_admin — только при membership у агента лида; иначе 404 как у неизвестного id.
    """
    query = (
        select(Lead)
        .join(Agent, Agent.id == Lead.agent_id)
        .where(Lead.id == lead_id)
    )
    if current_user.role == "super_admin":
        query = query.where(Agent.workspace_id == _require_workspace(current_user))
    else:
        query = query.where(
            select(AgentMember.id)
            .where(
                AgentMember.agent_id == Lead.agent_id,
                AgentMember.admin_user_id == current_user.id,
            )
            .exists()
        )
    lead = await db.scalar(query)
    if lead is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Lead not found"
        )
    return lead


@router.patch("/admin/leads/{lead_id}", response_model=LeadPayload)
async def update_lead_contacted(
    lead_id: str,
    payload: LeadContactedRequest,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Переключить «contacted». Идемпотентно в обе стороны."""
    lead = await _load_lead(db, lead_id, current_user)
    lead = await set_contacted(db, lead, payload.contacted)
    return serialize_lead(lead)


@router.get("/admin/leads/{lead_id}", response_model=LeadPayload)
async def get_lead(
    lead_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    lead = await _load_lead(db, lead_id, current_user)
    return serialize_lead(lead)
