"""HTTP-контроллеры admin-сессий: только HTTP, валидация, вызов сервисов."""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.i18n.core import _, get_locale_from_request
from app.modules.agents.exports import (
    TRANSCRIPT_ALREADY_SENT,
    TRANSCRIPT_NO_CONTACT_EMAIL,
    TRANSCRIPT_SENT,
    AgentRepository,
    logger,
)
from app.modules.auth.exports import require_chat_operator
from app.modules.chat.schemas import SessionListResponse
from app.modules.chat.services.attachments import remove_attachment_files
from app.integrations.email import (
    SMTP_NOT_CONFIGURED_MESSAGE,
    SMTP_SEND_FAILED_MESSAGE,
    SmtpNotConfigured,
    TranscriptSendFailed,
    send_email as send_transcript_email,
    smtp_is_configured,
)
from app.modules.chat.services.sessions import ChatSessionService
from app.modules.chat.services.transcripts import render_transcript
from app.modules.chat.services.visitors import (
    delete_visitor_data,
    verified_identity_email,
)
from app.modules.leads.exports import LeadService, TranscriptEmailResponse
from app.modules.users.exports import AdminUser
from app.modules.chat.repositories import ChatMessageRepository


router = APIRouter(prefix="/api/v1")


@router.get("/admin/sessions", response_model=SessionListResponse)
async def list_sessions(
    agent_id: Optional[str] = None,
    status: Optional[str] = None,
    keyword: Optional[str] = None,
    low_confidence: bool = False,
    unanswered: bool = False,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Список сессий с фильтрами статуса и качества (#42)."""
    return await ChatSessionService(db).list_for_admin(
        current_user,
        agent_id=agent_id,
        status_filter=status,
        keyword=keyword,
        low_confidence=low_confidence,
        unanswered=unanswered,
        skip=skip,
        limit=limit,
    )


@router.get("/admin/sessions/{session_id}/messages")
async def get_session_messages(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Список сообщений сессии."""
    return await ChatSessionService(db).list_admin_messages(session_id, current_user)


@router.delete("/admin/visitors/{visitor_id}")
async def delete_visitor(
    visitor_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """#46 — удалить данные посетителя и вернуть точные счётчики."""
    visitor_key = (visitor_id or "").strip()
    if not visitor_key:
        raise HTTPException(status_code=404, detail="Visitor not found")

    svc = ChatSessionService(db)
    agent_ids = await svc.visible_agent_ids(current_user)
    if not agent_ids:
        raise HTTPException(status_code=404, detail="Visitor not found")

    email = None
    for candidate in await AgentRepository(db).list_by_ids(agent_ids):
        email = verified_identity_email(candidate, visitor_key)
        if email:
            break

    counts = await delete_visitor_data(
        db, visitor_id=visitor_key, agent_ids=agent_ids, email=email
    )

    if counts["sessions"] == 0 and counts["leads"] == 0:
        await db.rollback()
        raise HTTPException(status_code=404, detail="Visitor not found")

    attachment_session_ids = counts.pop("attachment_session_ids", [])
    attachment_files = 0
    await db.commit()

    if attachment_session_ids:
        attachment_files = await asyncio.to_thread(
            remove_attachment_files, attachment_session_ids
        )

    logger.warning(
        "Админ %s удалил данные посетителя: %s",
        current_user.id,
        counts,
        extra={"event": "visitor.data.deleted_by_admin"},
    )

    return {
        "success": True,
        "visitor_id": visitor_key,
        "deleted": counts,
        "attachment_files": attachment_files,
        "total": sum(counts.values()),
    }


@router.post("/admin/sessions/{session_id}/takeover")
async def takeover_session(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Перехват сессии (takeover)."""
    session = await ChatSessionService(db).takeover(session_id, current_user)
    return {"success": True, "session": ChatSessionService.serialize_admin(session)}


@router.post("/admin/sessions/{session_id}/reply")
async def reply_to_session(
    session_id: str,
    request: Request,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Ответ без takeover (#43)."""
    body = await request.json()
    content = str(body.get("message") or body.get("content") or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="Missing message")

    message, session = await ChatSessionService(db).reply(
        session_id, content, current_user
    )
    return {
        "message_id": message.id,
        "session": ChatSessionService.serialize_admin(session),
    }


@router.post("/admin/sessions/{session_id}/release")
async def release_session_to_ai(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Вернуть диалог боту: ``mode="ai"``."""
    session = await ChatSessionService(db).release_to_ai(session_id, current_user)
    return {"session": ChatSessionService.serialize_admin(session)}


@router.post("/admin/sessions/{session_id}/resolve")
async def resolve_session(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Вопрос закрыт оператором."""
    session = await ChatSessionService(db).resolve(session_id, current_user)
    return {"session": ChatSessionService.serialize_admin(session)}


@router.post("/admin/sessions/{session_id}/reopen")
async def reopen_session(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Отменить resolve: ``active`` + ``ai``."""
    session = await ChatSessionService(db).reopen(session_id, current_user)
    return {"session": ChatSessionService.serialize_admin(session)}


@router.post(
    "/admin/sessions/{session_id}/email-transcript",
    response_model=TranscriptEmailResponse,
)
async def email_session_transcript(
    session_id: str,
    request: Request,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Отправить transcript сессии на contact email — ровно один раз."""
    svc = ChatSessionService(db)
    session = await svc.load_operable(session_id, current_user)
    agent = await AgentRepository(db).get_by_id(session.agent_id)
    locale = get_locale_from_request(request)

    if session.transcript_sent_at is not None:
        return TranscriptEmailResponse(
            success=True,
            sent=False,
            already_sent=True,
            recipient=session.contact_email,
            sent_at=session.transcript_sent_at,
            message=_(TRANSCRIPT_ALREADY_SENT, locale=locale),
        )

    recipient = (session.contact_email or "").strip()
    if not recipient:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_(TRANSCRIPT_NO_CONTACT_EMAIL, locale=locale),
        )

    if not smtp_is_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_(SMTP_NOT_CONFIGURED_MESSAGE, locale=locale),
        )

    messages = await ChatMessageRepository(db).list_for_session(session.id)

    lead_service = LeadService(db)
    claimed, sent_at = await lead_service.touch_transcript_sent(session.id)
    if not claimed:
        return TranscriptEmailResponse(
            success=True,
            sent=False,
            already_sent=True,
            recipient=recipient,
            sent_at=sent_at,
            message=_(TRANSCRIPT_ALREADY_SENT, locale=locale),
        )

    body = render_transcript(
        agent_name=getattr(agent, "name", None) if agent else None,
        session_public_id=session.session_id,
        messages=messages,
        created_at=session.created_at,
        contact_name=session.contact_name,
    )
    title = (getattr(agent, "name", None) if agent else None) or settings.app_name
    try:
        await send_transcript_email(
            recipient=recipient,
            subject=f"{title} — conversation transcript ({session.session_id})",
            body=body,
        )
    except SmtpNotConfigured as error:
        await lead_service.release_transcript_claim(session.id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_(SMTP_NOT_CONFIGURED_MESSAGE, locale=locale),
        ) from error
    except TranscriptSendFailed as error:
        await lead_service.release_transcript_claim(session.id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=_(SMTP_SEND_FAILED_MESSAGE, locale=locale),
        ) from error

    logger.info(
        "Транскрипт сессии %s отправлен по email админом %s",
        session.session_id,
        current_user.id,
        extra={"event": "chat.transcript.emailed", "session_id": session.session_id},
    )
    return TranscriptEmailResponse(
        success=True,
        sent=True,
        already_sent=False,
        recipient=recipient,
        sent_at=sent_at,
        message=_(TRANSCRIPT_SENT, locale=locale),
    )


@router.post("/admin/sessions/send")
async def send_session_message(
    request: Request,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Сообщение оператора в сессию (legacy shape ``{"success": True}``)."""
    body = await request.json()
    session_id = body.get("session_id")
    content = str(body.get("content") or body.get("message") or "").strip()

    if not session_id or not content:
        raise HTTPException(status_code=400, detail="Missing session_id or content")

    await ChatSessionService(db).reply(str(session_id), content, current_user)
    return {"success": True}
