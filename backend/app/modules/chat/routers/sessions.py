"""HTTP-контроллеры чата: только HTTP, валидация, вызов сервисов."""

from __future__ import annotations

from typing import Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.agents.exports import (
    Agent,
    enforce_signed_visitor_identity,
    enforce_widget_origin_whitelist,
    logger,
)
from app.modules.chat.models import ChatMessage, ChatSession
from app.modules.chat.schemas import (
    SessionEndResponse,
)
from app.modules.chat.services.handoff import session_mode
from app.modules.chat.services.sessions import (
    resolve_public_chat_session,
)


router = APIRouter(prefix="/api/v1")

@router.post("/chat/session:end", response_model=SessionEndResponse)
async def end_chat_session(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Посетитель: «завершить чат» (#75).

    Публичный аналог operator resolve: `closed_by='visitor'` — сигнал для
    классификатора «посетитель закончил» (idle-sweep оставляет NULL).

    Владение как у `/chat/release`: живой агент, подпись (#46), сессия этого
    агента и посетителя — иначе тот же 404, id сессии не подтверждается.
    Повторное закрытие — no-op с тем же ответом.
    """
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

    agent = (
        await db.execute(select(Agent).where(Agent.id == agent_id))
    ).scalar_one_or_none()
    if not agent or getattr(agent, "deleted_at", None) or not agent.is_active:
        raise HTTPException(status_code=404, detail="Session not found")

    enforce_signed_visitor_identity(agent, visitor_id)

    session = await resolve_public_chat_session(db, session_public_id)
    if (
        not session
        or session.agent_id != agent.id
        or not session.visitor_id
        or session.visitor_id != visitor_id
    ):
        raise HTTPException(status_code=404, detail="Session not found")

    enforce_widget_origin_whitelist(agent, request)

    session.status = "closed"
    session.closed_by = "visitor"
    session.updated_at = func.now()
    await db.commit()
    await db.refresh(session)

    logger.info(
        "Посетитель завершил сессию %s (агент %s)",
        session.session_id,
        agent.id,
        extra={"event": "chat.session.ended", "agent_id": agent.id, "session_id": session.session_id},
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
    """#46 — «какая сессия моя?» для известной identity посетителя.

    Второй acceptance box. session id виджета в `localStorage` — второе устройство
    не видит; маршрут привязывает *identity* к нити. Поиск по агенту и посетителю;
    отдаёт только id, доступный и через `GET /chat/messages` с тем же `visitor_id`.
    Неизвестная identity → `{"session_id": null}`.

    Подписанные агенты — HMAC первым (`identity_mismatch`/403). Без секрета —
    прежнее поведение unsigned (добавка, не ломающее изменение).
    """
    result = await db.execute(select(Agent).where(Agent.id == agent_id))
    agent = result.scalar_one_or_none()
    if not agent or getattr(agent, "deleted_at", None) or not agent.is_active:
        raise HTTPException(status_code=404, detail="Agent not found")

    enforce_signed_visitor_identity(agent, visitor_id)
    enforce_widget_origin_whitelist(agent, request)

    identity = (visitor_id or "").strip()
    if not identity:
        return {"session_id": None, "status": None, "mode": None}

    session = (
        await db.execute(
            select(ChatSession)
            .where(
                ChatSession.agent_id == agent.id,
                ChatSession.visitor_id == identity,
                ChatSession.status != "closed",
            )
            .order_by(ChatSession.created_at.desc(), ChatSession.id.desc())
            .limit(1)
        )
    ).scalars().first()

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
    """Сообщения посетителя:
    - без role — все сообщения (восстановление истории);
    - role=assistant — только ответы ассистента (поллинг ответов оператора);
    - visitor_id — владелец сессии; нет/несовпадение → всегда 404 (без подтверждения существования сессии).
    """
    # Публичный session_id → внутренняя DB id, затем сообщения
    session = await resolve_public_chat_session(db, session_id)

    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    agent_result = await db.execute(select(Agent).where(Agent.id == session.agent_id))
    agent = agent_result.scalar_one_or_none()
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")

    # #46: поддельный/stale hash → 403 `identity_mismatch` (до ownership 404).
    # Требование подписи публично в `/config:public` (`identity_required`).
    enforce_signed_visitor_identity(agent, visitor_id)

    # session_id перечислим в рамках agent — транскрипт только владельцу-visitor.
    # #46: второй gate — подпись доказала кто; ownership — что он владеет транскриптом.
    if session.visitor_id and session.visitor_id != (visitor_id or ""):
        raise HTTPException(status_code=404, detail="Session not found")

    # Закрытая сессия → []; SDK сбрасывает sessionId и начинает новую
    if session.status == "closed":
        return []

    enforce_widget_origin_whitelist(agent, request)

    # Условия фильтра
    conditions = [
        ChatMessage.session_id == session.id,
        ChatMessage.id > after_id,
    ]
    if role:
        conditions.append(ChatMessage.role == role)

    result = await db.execute(
        select(ChatMessage).where(*conditions).order_by(ChatMessage.id.asc())
    )
    messages = result.scalars().all()

    return [
        {
            "id": msg.id,
            "role": msg.role,
            "content": msg.content,
            "sources": msg.sources or [],
            # #41: thumbs в БД — после reload виден голос посетителя.
            "rating": msg.rating if msg.rating is not None else 0,
            # #70/#60: источник ответа в перезагруженном транскрипте;
            # чтобы виджет скрывал thumbs на `scripted`. NULL на обычном ходе → `ai`.
            "mode": msg.mode or "ai",
            "sender_type": msg.sender_type,
            "created_at": msg.created_at.isoformat() if msg.created_at else None,
        }
        for msg in messages
    ]

