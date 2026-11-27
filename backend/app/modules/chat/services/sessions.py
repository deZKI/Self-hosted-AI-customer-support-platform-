"""Сессии чата: создание, резолв, prechat, сериализация admin."""

from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from fastapi import Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.middleware import get_request_client_ip
from app.modules.agents.exports import Agent, logger
from app.modules.chat.models import ChatSession
from app.modules.chat.repositories.session_repository import ChatSessionRepository
from app.modules.chat.schemas import ChatRequest
from app.modules.chat.services.handoff import session_mode
from app.modules.leads.exports import SOURCE_PRECHAT, LeadService
from app.modules.webhooks.exports import enqueue_webhook

async def get_or_create_chat_session(
    agent: Agent,
    request: ChatRequest,
    http_request: Request,
    db: AsyncSession,
) -> ChatSession:
    """Найти активную сессию или создать новую."""
    agent_id = agent.id
    repo = ChatSessionRepository(db)
    session = None
    visitor_mismatch = False
    if request.session_id:
        session = await repo.find_active_by_agent_and_public_id(
            agent_id, request.session_id
        )
        # Сессия другого посетителя не усыновляется: session_id перечислимы,
        # нельзя дописывать/читать чужой транскрипт.
        if session and session.visitor_id and session.visitor_id != (
            request.visitor_id or ""
        ):
            visitor_mismatch = True
            session = None

    if session:
        return session

    client_ip = get_request_client_ip(http_request)
    user_agent = http_request.headers.get("User-Agent", "")

    country = None
    if request.timezone:
        timezone_country_map = {
            "Asia/Shanghai": "Китай",
            "Asia/Beijing": "Китай",
            "Asia/Hong_Kong": "Гонконг",
            "Asia/Tokyo": "Япония",
            "Asia/Seoul": "Корея",
            "Asia/Singapore": "Сингапур",
            "Europe/London": "Великобритания",
            "Europe/Paris": "Франция",
            "Europe/Berlin": "Германия",
            "America/New_York": "США",
            "America/Los_Angeles": "США",
            "America/Chicago": "США",
            "America/Toronto": "Канада",
            "Australia/Sydney": "Австралия",
        }
        country = timezone_country_map.get(request.timezone)

    requested_session_id = (
        request.session_id or f"sess_{agent_id}_{uuid.uuid4().hex[:12]}"
    )
    if visitor_mismatch:
        # Чужой id упрётся в unique active-session и вернёт чужую строку — mint новый public id.
        requested_session_id = f"sess_{agent_id}_{uuid.uuid4().hex[:12]}"
    session = ChatSession(
        agent_id=agent_id,
        session_id=requested_session_id,
        locale=request.locale,
        visitor_id=request.visitor_id,
        visitor_ip=client_ip,
        visitor_user_agent=user_agent[:500] if user_agent else None,
        visitor_country=country,
    )
    await repo.create(session)
    # #47: в той же транзакции, что строка — «сессия есть» и «доставка в очереди»
    # не расходятся. Только INSERT; POST в планировщике, не на chat request.
    enqueue_webhook(
        db,
        agent,
        "session.created",
        {
            "session_id": requested_session_id,
            "visitor_id": request.visitor_id,
            "locale": request.locale,
        },
    )
    try:
        await db.commit()
        await repo.refresh(session)
    except IntegrityError:
        await db.rollback()
        session = await repo.find_active_by_agent_and_public_id(
            agent_id, requested_session_id
        )
        if not session:
            raise

    return session


async def absorb_prechat_submission(
    db: AsyncSession,
    agent: Agent,
    session: ChatSession,
    prechat,
) -> None:
    """Prechat → метаданные сессии и один lead (#41).

    Идемпотентно: `upsert_lead` по сессии — повторная отправка правит lead,
    не создаёт второй. Пустая форма ничего не пишет.
    """
    name = (getattr(prechat, "name", None) or "").strip()
    email = (getattr(prechat, "email", None) or "").strip()
    if not name and not email:
        return
    try:
        await LeadService(db).upsert_lead(
            agent=agent,
            session=session,
            session_public_id=session.session_id,
            name=name or None,
            email=email or None,
            source=SOURCE_PRECHAT,
            commit=False,
        )
        await db.commit()
    except Exception as error:  # identity capture must never break the chat
        await db.rollback()
        logger.warning(
            "Prechat capture для сессии %s пропущен: %s", session.session_id, error
        )

async def resolve_public_chat_session(
    db: AsyncSession,
    session_id: str,
) -> Optional[ChatSession]:
    """Публичная сессия по бизнес-`session_id`."""
    return await ChatSessionRepository(db).resolve_public(session_id)


async def resolve_admin_chat_session(
    db: AsyncSession,
    session_id: str,
) -> Optional[ChatSession]:
    """Сессия для админки по первичному ключу БД."""
    return await ChatSessionRepository(db).get_by_id(session_id)

def serialize_admin_session(session: ChatSession) -> Dict[str, Any]:
    """Объект сессии для action-эндпоинтов #43.

    Оси `status`, `mode`, `human_replied_at` — консоль перерисует строку без refetch.
    """
    return {
        "id": session.id,
        "session_id": session.session_id,
        "visitor_id": session.visitor_id,
        "status": session.status,
        "mode": session_mode(session),
        "human_replied_at": session.human_replied_at.isoformat()
        if session.human_replied_at
        else None,
        "message_count": session.message_count or 0,
        "created_at": session.created_at.isoformat() if session.created_at else None,
        "updated_at": session.updated_at.isoformat() if session.updated_at else None,
    }

