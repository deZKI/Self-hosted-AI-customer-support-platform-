"""HTTP-контроллеры публичных сессий: только HTTP, валидация, вызов сервисов."""

from __future__ import annotations

from typing import Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
import logging
logger = logging.getLogger(__name__)
from app.modules.agents.exports.services import AgentService
from app.modules.agents.exports.services import (
    enforce_signed_visitor_identity,
    enforce_widget_origin_whitelist,
)
from app.modules.chat.models.session import session_mode
from app.modules.chat.repositories import ChatMessageRepository
from app.modules.chat.schemas import (
    SessionEndResponse,
)
from app.modules.chat.services.sessions import ChatSessionService


router = APIRouter(prefix="/api/v1")


async def _live_agent_or_404(db: AsyncSession, agent_id: str):
    agent = await AgentService(db).get_row_by_id(agent_id)
    if not agent or agent.is_deleted or not agent.is_active:
        raise HTTPException(status_code=404, detail="Session not found")
    return agent


@router.post("/chat/session:end", response_model=SessionEndResponse)
async def end_chat_session(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Посетитель: «завершить чат» (#75)."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    agent_id = str(body.get("agent_id") or "").strip()
    session_public_id = str(body.get("session_id") or "").strip()
    visitor_id = str(body.get("visitor_id") or "").strip()

    if not agent_id or not session_public_id or not visitor_id:
        raise HTTPException(
            status_code=400,
            detail="Missing agent_id, session_id or visitor_id",
        )

    agent = await _live_agent_or_404(db, agent_id)
    enforce_signed_visitor_identity(agent, visitor_id)

    svc = ChatSessionService(db)
    session = await svc.resolve_public(session_public_id)
    if (
        not session
        or session.agent_id != agent.id
        or not session.visitor_id
        or session.visitor_id != visitor_id
    ):
        raise HTTPException(status_code=404, detail="Session not found")

    enforce_widget_origin_whitelist(agent, request)

    session = await svc.end_by_visitor(session)

    logger.info(
        "Посетитель завершил сессию %s (агент %s)",
        session.session_id,
        agent.id,
        extra={
            "event": "chat.session.ended",
            "agent_id": agent.id,
            "session_id": session.session_id,
        },
    )

    return SessionEndResponse(
        success=True,
        session_id=session.session_id,
        status=session.status,
        closed_by=session.closed_by,
    )


@router.get("/chat/session:current")
async def get_current_visitor_session(
    agent_id: str,
    request: Request,
    visitor_id: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    """#46 — «какая сессия моя?» для известной identity посетителя."""
    agent = await AgentService(db).get_row_by_id(agent_id)
    if not agent or agent.is_deleted or not agent.is_active:
        raise HTTPException(status_code=404, detail="Agent not found")

    enforce_signed_visitor_identity(agent, visitor_id)
    enforce_widget_origin_whitelist(agent, request)

    identity = (visitor_id or "").strip()
    if not identity:
        return {"session_id": None, "status": None, "mode": None}

    session = await ChatSessionService(db).find_open_for_visitor(agent.id, identity)

    return {
        "session_id": session.session_id if session else None,
        "status": session.status if session else None,
        "mode": session_mode(session) if session else None,
    }


@router.get("/chat/messages")
async def get_chat_messages(
    session_id: str,
    request: Request,
    after_id: int = 0,
    role: Optional[str] = None,
    visitor_id: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    """Сообщения посетителя (история / поллинг)."""
    session = await ChatSessionService(db).resolve_public(session_id)

    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    agent = await AgentService(db).get_row_by_id(session.agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")

    enforce_signed_visitor_identity(agent, visitor_id)

    if session.visitor_id and session.visitor_id != (visitor_id or ""):
        raise HTTPException(status_code=404, detail="Session not found")

    if session.status == "closed":
        return []

    enforce_widget_origin_whitelist(agent, request)

    messages = await ChatMessageRepository(db).list_after_id(
        session.id, after_id=after_id
    )
    if role:
        messages = [msg for msg in messages if msg.role == role]

    return [
        {
            "id": msg.id,
            "role": msg.role,
            "content": msg.content,
            "sources": msg.sources or [],
            "rating": msg.rating if msg.rating is not None else 0,
            "mode": msg.mode or "ai",
            "sender_type": msg.sender_type,
            "created_at": msg.created_at.isoformat() if msg.created_at else None,
        }
        for msg in messages
    ]
