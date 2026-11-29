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
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.exports.services import (

    get_current_admin,

    require_chat_operator,

)
from app.modules.agents.exports.services import agent_paused_forbidden
from app.modules.agents.exports.services import enforce_widget_origin_whitelist
from app.modules.leads.entities import LeadPayload
from app.modules.leads.schemas import (
    LeadContactedRequest,
    LeadListResponse,
    LeadSubmitRequest,
)
from app.core.database import get_db
from app.modules.users.exports.services import AdminPrincipal as AdminUser
from app.modules.leads.models import Lead
from app.modules.leads.service import SOURCE_OFFLINE_FORM, LeadService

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
    service = LeadService(db)
    agent = await service.get_public_agent(payload.agent_id)
    if agent is None or getattr(agent, "deleted_at", None):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found"
        )
    if not agent.is_active:
        raise agent_paused_forbidden()

    enforce_widget_origin_whitelist(agent, request)

    session = None
    if payload.session_id:
        session = await service.find_chat_session(agent.id, payload.session_id)
        if session is None:
            logger.info(
                "Лид отправлен для агента %s с неизвестным session id %r",
                agent.id,
                payload.session_id,
            )

    lead, created = await service.upsert_lead(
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
        extra={
            "event": "lead.upserted",
            "agent_id": agent.id,
            "session_id": lead.session_id,
        },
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
    rows, total, uncontacted = await LeadService(db).list_for_operator(
        current_user,
        agent_id=agent_id,
        contacted=contacted,
        skip=skip,
        limit=limit,
    )
    return LeadListResponse(
        items=[serialize_lead(row) for row in rows],
        total=total,
        uncontacted=uncontacted,
    )


@router.patch("/admin/leads/{lead_id}", response_model=LeadPayload)
async def update_lead_contacted(
    lead_id: str,
    payload: LeadContactedRequest,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Переключить «contacted». Идемпотентно в обе стороны."""
    service = LeadService(db)
    lead = await service.get_visible(lead_id, current_user)
    lead = await service.set_contacted(lead, payload.contacted)
    return serialize_lead(lead)


@router.get("/admin/leads/{lead_id}", response_model=LeadPayload)
async def get_lead(
    lead_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    lead = await LeadService(db).get_visible(lead_id, current_user)
    return serialize_lead(lead)
