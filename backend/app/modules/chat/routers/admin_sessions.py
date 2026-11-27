"""HTTP-контроллеры чата: только HTTP, валидация, вызов сервисов."""

from __future__ import annotations

import asyncio
from typing import List, Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    status,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.i18n.core import _, get_locale_from_request
from app.modules.agents.exports import (
    TRANSCRIPT_ALREADY_SENT,
    TRANSCRIPT_NO_CONTACT_EMAIL,
    TRANSCRIPT_SENT,
    Agent,
    AgentMember,
    logger,
    require_agent_for_admin,
)
from app.modules.auth.exports import require_chat_operator
from app.modules.chat.entities import SessionListItem
from app.modules.chat.models import ChatMessage, ChatSession
from app.modules.chat.schemas import (
    SessionListResponse,
)
from app.modules.chat.services.answer_quality import (
    LOW_CONFIDENCE_THRESHOLD,
)
from app.modules.chat.services.attachments import remove_attachment_files
from app.modules.chat.services.handoff import mark_human_replied, session_mode, set_mode
from app.modules.chat.services.sessions import (
    resolve_admin_chat_session,
    serialize_admin_session,
)
from app.modules.chat.services.transcripts import (
    SMTP_NOT_CONFIGURED_MESSAGE,
    SMTP_SEND_FAILED_MESSAGE,
    SmtpNotConfigured,
    TranscriptSendFailed,
    render_transcript,
    send_transcript_email,
    smtp_is_configured,
)
from app.modules.chat.services.visitor_deletion import delete_visitor_data
from app.modules.chat.services.visitor_identity import (
    verified_identity_email,
)
from app.modules.leads.exports import LeadService, TranscriptEmailResponse
from app.modules.users.exports import AdminUser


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
    """Список сессий.

    Фильтры по статусу и ключевым словам.

    #3b: `skip`/`limit` валидируются, а не принимаются как любой int. Раньше
    `limit=-1` отдавал все строки, `limit=0` — пусто; SPA не мог пагинировать
    и отличить «нет сессий» от «плохой запрос».

    #42: два фильтра качества выбирают *сессии*, не сообщения: сессия в списке,
    если хотя бы одно сообщение ассистента проходит порог. Это EXISTS-подзапросы:
    десять плохих ответов — всё равно одна строка; фильтры дополняют существующие
    параметры, а не заменяют их.
    """
    query = select(ChatSession)
    if agent_id:
        await require_agent_for_admin(db, agent_id, current_user)
        query = query.where(ChatSession.agent_id == agent_id)
    elif current_user.role == "super_admin":
        # super_admin: обязателен workspace_id и фильтр по workspace
        if not current_user.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current admin has no workspace assigned",
            )
        query = query.join(Agent, Agent.id == ChatSession.agent_id).where(
            Agent.workspace_id == current_user.workspace_id
        )
    else:
        # admin/support агента: фильтр по membership
        member_agent_ids = await db.execute(
            select(AgentMember.agent_id).where(
                AgentMember.admin_user_id == current_user.id
            )
        )
        ids = [row[0] for row in member_agent_ids.all()]
        query = query.where(ChatSession.agent_id.in_(ids or ["__none__"]))

    # Фильтр по статусу
    if status:
        query = query.where(ChatSession.status == status)

    # Поиск по visitor_id
    if keyword:
        query = query.where(ChatSession.visitor_id.ilike(f"%{keyword}%"))

    # #42 quality filters: at least one assistant message that is weak or unanswered.
    if low_confidence:
        query = query.where(
            select(ChatMessage.id)
            .where(
                ChatMessage.session_id == ChatSession.id,
                ChatMessage.role == "assistant",
                ChatMessage.confidence.isnot(None),
                ChatMessage.confidence < LOW_CONFIDENCE_THRESHOLD,
            )
            .exists()
        )
    if unanswered:
        query = query.where(
            select(ChatMessage.id)
            .where(
                ChatMessage.session_id == ChatSession.id,
                ChatMessage.role == "assistant",
                ChatMessage.is_unanswered.is_(True),
            )
            .exists()
        )

    # Сортировка по updated_at DESC
    query = query.order_by(ChatSession.updated_at.desc().nulls_first())

    # Общее число записей
    count_query = select(func.count()).select_from(query.subquery())
    total_result = await db.execute(count_query)
    total = total_result.scalar() or 0

    # Пагинация
    query = query.offset(skip).limit(limit)
    result = await db.execute(query)
    sessions = result.scalars().all()

    # Последнее сообщение каждой сессии
    items = []
    for session in sessions:
        # Запрос последнего сообщения
        last_msg_result = await db.execute(
            select(ChatMessage.content)
            .where(ChatMessage.session_id == session.id)
            .order_by(ChatMessage.created_at.desc())
            .limit(1)
        )
        last_msg = last_msg_result.scalar_one_or_none()

        items.append(
            SessionListItem(
                id=session.id,
                session_id=session.session_id,
                visitor_id=session.visitor_id,
                visitor_country=session.visitor_country,
                visitor_city=session.visitor_city,
                status=session.status,
                mode=session_mode(session),
                # #41/#72: the prechat identity rides along so the console's
                # заголовок транскрипта с именем посетителя без второго запроса.
                contact_name=session.contact_name,
                contact_email=session.contact_email,
                human_replied_at=session.human_replied_at,
                message_count=session.message_count,
                created_at=session.created_at,
                updated_at=session.updated_at,
                last_message=last_msg[:100] if last_msg else None,  # Обрезка длины
            )
        )

    return SessionListResponse(items=items, total=total)


@router.get("/admin/sessions/{session_id}/messages")
async def get_session_messages(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Список сообщений сессии.
    """
    session = await resolve_admin_chat_session(db, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    await require_agent_for_admin(db, session.agent_id, current_user)

    result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session.id)
        .order_by(ChatMessage.created_at.asc())
    )
    messages = result.scalars().all()

    return [
        {
            "id": msg.id,
            "role": msg.role,
            "content": msg.content,
            "sources": msg.sources or [],
            # #42: триаж в admin-транскрипте — confidence/is_unanswered; NULL — тире, не 0.0.
            "confidence": msg.confidence,
            "is_unanswered": bool(msg.is_unanswered),
            # #60: источник ответа `ai`|`scripted` — для транскрипта.
            "mode": msg.mode or "ai",
            # #60: `keyword` только при реальном FAQ-hit; NULL — apology или `ai`.
            "matched_by": msg.matched_by,
            # #41: thumbs в ответе — сессия рендерит голоса без второго запроса.
            "rating": msg.rating if msg.rating is not None else 0,
            "sender_type": msg.sender_type,
            "created_at": msg.created_at.isoformat() if msg.created_at else None,
        }
        for msg in messages
    ]

# --- #46: удаление данных посетителя ---------------------------------------

async def visible_agent_ids(db: AsyncSession, current_user: AdminUser) -> List[str]:
    """Все агенты, на которых вызывающий может действовать, для sweep в scope workspace.

    Как `list_sessions`: super admin — агенты workspace; member — свои агенты.
    Посетитель один на всех ботов workspace — удаление охватывает все его сессии.
    """
    if current_user.role == "super_admin":
        if not current_user.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current admin has no workspace assigned",
            )
        result = await db.execute(
            select(Agent.id).where(Agent.workspace_id == current_user.workspace_id)
        )
        return [row[0] for row in result.all()]

    result = await db.execute(
        select(AgentMember.agent_id).where(
            AgentMember.admin_user_id == current_user.id
        )
    )
    return [row[0] for row in result.all()]

@router.delete("/admin/visitors/{visitor_id}")

async def delete_visitor(
    visitor_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """#46 — удалить данные посетителя и вернуть точные счётчики.

    Сначала дети, одна транзакция: leads, messages, sessions. Commit только
    после всех DELETE — иначе посетитель не «наполовину» стёрт.

    Посетитель только в чужом workspace → 0 строк, 404 — без подтверждения
    существования чужого visitor.
    """
    visitor_key = (visitor_id or "").strip()
    if not visitor_key:
        raise HTTPException(status_code=404, detail="Visitor not found")

    agent_ids = await visible_agent_ids(db, current_user)
    if not agent_ids:
        raise HTTPException(status_code=404, detail="Visitor not found")

    # Подписанная identity (#46) даёт verified email; sweep лидов по адресу — offline
    # до сессии. Unsigned id не матчит строки — удаление не lookup чужого email.
    email = None
    agent_rows = await db.execute(select(Agent).where(Agent.id.in_(agent_ids)))
    for candidate in agent_rows.scalars().all():
        email = verified_identity_email(candidate, visitor_key)
        if email:
            break

    counts = await delete_visitor_data(
        db, visitor_id=visitor_key, agent_ids=agent_ids, email=email
    )

    if counts["sessions"] == 0 and counts["leads"] == 0:
        # Ничего не матчилось: DELETE без строк, транзакция caller держит чтения агентов.
        await db.rollback()
        raise HTTPException(status_code=404, detail="Visitor not found")

    # #71: каталоги вложений — после commit строк; rollback не трогает байты.
    # Blocking IO вне event loop.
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
        # Консоль показывает числа удалённых сессий/сообщений;
        # `total` is what it shows when a single count is asked for.
        "total": sum(counts.values()),
    }


@router.post("/admin/sessions/{session_id}/takeover")

async def takeover_session(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Перехват сессии (takeover).

    #43: takeover — сильная форма handoff: глушит бота *и* фиксирует, кто
    должен отвечать (`mode="human"`).
    """
    session = await resolve_admin_chat_session(db, session_id)

    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    await require_agent_for_admin(db, session.agent_id, current_user)

    session.status = "taken_over"
    set_mode(session, "human")
    session.updated_at = func.now()
    await db.commit()
    await db.refresh(session)

    return {"success": True, "session": serialize_admin_session(session)}


async def _load_operable_session(
    db: AsyncSession, session_id: str, current_user: AdminUser
) -> ChatSession:
    """Сессия, с которой оператор может работать.

    Чужой workspace — тот же 404, что неизвестный id.
    """
    session = await resolve_admin_chat_session(db, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    try:
        await require_agent_for_admin(db, session.agent_id, current_user)
    except HTTPException as error:
        if error.status_code in (403, 404, 410):
            raise HTTPException(status_code=404, detail="Session not found") from error
        raise
    return session


async def _post_human_message(
    db: AsyncSession,
    session: ChatSession,
    content: str,
    current_user: AdminUser,
) -> ChatMessage:
    """Сохранить сообщение оператора и first-reply time (#43)."""
    message = ChatMessage(
        session_id=session.id,
        role="assistant",
        content=content,
        sender_type="human",  # Пометить как сообщение оператора
        sender_id=str(current_user.id),  # Сохранить ID отправителя
    )
    db.add(message)

    session.message_count = (session.message_count or 0) + 1
    session.updated_at = func.now()
    first_human_reply = mark_human_replied(session)
    await db.commit()
    await db.refresh(message)
    await db.refresh(session)

    if first_human_reply:
        logger.info(
            "Первый ответ оператора в сессии %s от админа %s",
            session.id,
            current_user.id,
            extra={"event": "chat.human.first_reply", "session_id": session.id},
        )

    from app.modules.chat.services.websocket import manager

    await manager.publish(
        {
            "type": "new_message",
            "sessionId": session.id,
            "sessionDbId": session.id,
            "sessionPublicId": session.session_id,
            "role": "assistant",
            "content": content,
        }
    )
    return message


@router.post("/admin/sessions/{session_id}/reply")
async def reply_to_session(
    session_id: str,
    request: Request,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Ответ без takeover (#43).

    ``status`` не меняется. ``mode="human"`` и ``human_replied_at`` при первом
    ответе — бот молчит до release в ``ai`` («ответить и отдать боту»).
    """
    body = await request.json()
    content = str(body.get("message") or body.get("content") or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="Missing message")

    session = await _load_operable_session(db, session_id, current_user)

    set_mode(session, "human")
    message = await _post_human_message(db, session, content, current_user)

    return {
        "message_id": message.id,
        "session": serialize_admin_session(session),
    }


@router.post("/admin/sessions/{session_id}/release")
async def release_session_to_ai(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Вернуть диалог боту: ``mode="ai"``.

    taken_over → ``active`` (gate требует оба). terminal status не воскрешаем — `reopen`.
    """
    session = await _load_operable_session(db, session_id, current_user)

    set_mode(session, "ai")
    if session.status == "taken_over":
        session.status = "active"
    session.updated_at = func.now()
    await db.commit()
    # `updated_at` — SQL expression, expire после flush; refresh без lazy IO вне greenlet.
    await db.refresh(session)

    return {"session": serialize_admin_session(session)}


@router.post("/admin/sessions/{session_id}/resolve")
async def resolve_session(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Вопрос закрыт оператором. Не то же, что timeout ``closed``."""
    session = await _load_operable_session(db, session_id, current_user)

    session.status = "resolved"
    session.updated_at = func.now()
    await db.commit()
    # `updated_at` — SQL expression, expire после flush; refresh без lazy IO вне greenlet.
    await db.refresh(session)

    return {"session": serialize_admin_session(session)}


@router.post("/admin/sessions/{session_id}/reopen")
async def reopen_session(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Отменить resolve: ``active`` + ``ai``."""
    session = await _load_operable_session(db, session_id, current_user)

    session.status = "active"
    set_mode(session, "ai")
    session.updated_at = func.now()
    await db.commit()
    # `updated_at` — SQL expression, expire после flush; refresh без lazy IO вне greenlet.
    await db.refresh(session)

    return {"session": serialize_admin_session(session)}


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
    """Отправить transcript сессии на contact email — **ровно один раз**.

    Claim через условный `UPDATE ... WHERE transcript_sent_at IS NULL` *до*
    сборки письма: два конкурентных вызова (двойной клик, ручная отправка vs
    закрытие планировщиком, два прогона scheduler) не отправят оба — один
    выигрывает строку, второй видит `already_sent: true` с тем же телом.

    Ненастроенный SMTP — конфигурация, не краш: 503 с локализованным
    "SMTP is not configured" / «SMTP не настроен». Сбой SMTP снимает claim для
    retry и отвечает 502 — никогда 500.
    """
    session = await _load_operable_session(db, session_id, current_user)
    agent = await db.scalar(select(Agent).where(Agent.id == session.agent_id))
    locale = get_locale_from_request(request)

    # Уже отправлено: стабильный ответ без SMTP — повторный клик не шлёт письмо.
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

    # SMTP ДО claim: 503 не должен сжечь единственную попытку.
    if not smtp_is_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_(SMTP_NOT_CONFIGURED_MESSAGE, locale=locale),
        )

    from app.modules.chat.repositories import ChatMessageRepository

    messages = await ChatMessageRepository(db).list_for_session(session.id)

    lead_service = LeadService(db)
    claimed, sent_at = await lead_service.touch_transcript_sent(session.id)
    if not claimed:
        # Проиграли гонку (второй запрос между check и claim).
        return TranscriptEmailResponse(
            success=True,
            sent=False,
            already_sent=True,
            recipient=recipient,
            sent_at=sent_at,
            message=_(TRANSCRIPT_ALREADY_SENT, locale=locale),
        )

    body = render_transcript(
        agent_name=getattr(agent, "name", None),
        session_public_id=session.session_id,
        messages=messages,
        created_at=session.created_at,
        contact_name=session.contact_name,
    )
    title = getattr(agent, "name", None) or settings.app_name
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
        # Claim снят для retry; 502 вместо 500 с traceback.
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
    """Сообщение оператора в сессию.

    #43: takeover больше не обязателен — тот же write path, что у `reply`,
    чтобы ответить на один вопрос без полного перехвата. Маршрут и форма
    ``{"success": True}`` для существующих клиентов не менялись.
    """
    body = await request.json()
    session_id = body.get("session_id")
    content = str(body.get("content") or body.get("message") or "").strip()

    if not session_id or not content:
        raise HTTPException(status_code=400, detail="Missing session_id or content")

    session = await _load_operable_session(db, session_id, current_user)

    set_mode(session, "human")
    message = await _post_human_message(db, session, content, current_user)

    return {"success": True, "message_id": message.id}
