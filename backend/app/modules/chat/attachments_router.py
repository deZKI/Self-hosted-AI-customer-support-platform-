"""Вложения чата посетителя (#71) — загрузка и чтение метаданных.

Оба маршрута **публичные**, как соседи под ``/api/v1/chat``: агент живой,
whitelist origin виджета, посетитель владеет сессией файла. Admin token не читается.

Строка — ``models.ChatAttachment``; байты — ``<CHAT_ATTACHMENTS_ROOT>/<session_id>/``.
Текст разобранного документа только для промпта, эндпоинты его не возвращают.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.exports import (
    AGENT_PAUSED_DETAIL,
    enforce_signed_visitor_identity,
    enforce_widget_origin_whitelist,
)
from app.modules.chat.entities import ChatAttachmentPayload
from app.modules.chat.schemas import (
    ATTACHMENT_MAX_FILE_BYTES,
    ATTACHMENT_MAX_FILES,
    ChatRequest,
)
from app.core.database import get_db
from app.modules.agents.exports import Agent
from app.modules.chat.models import ChatAttachment, ChatSession
from app.modules.chat.attachment_service import (
    ALLOWED_ATTACHMENT_EXTENSIONS,
    AttachmentService,
    attachment_extension,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["attachments"])

#: Текст отказа для посетителя: одно предложение на правило, если клиент
#: рендерит только `detail`.
TOO_MANY_FILES_DETAIL = f"At most {ATTACHMENT_MAX_FILES} files per conversation"
FILE_TOO_LARGE_DETAIL = (
    f"Each file must be {ATTACHMENT_MAX_FILE_BYTES // (1024 * 1024)}MB or smaller"
)
EMPTY_FILE_DETAIL = "Empty file"
UNSUPPORTED_TYPE_DETAIL = (
    "Unsupported file type (allowed: "
    + ", ".join(sorted(ALLOWED_ATTACHMENT_EXTENSIONS))
    + ")"
)
SESSION_NOT_FOUND_DETAIL = "Session not found"

async def _load_live_agent(db: AsyncSession, agent_id: str) -> Agent:
    """Агент существует, не удалён и активен — как у соседних маршрутов."""
    agent = (
        await db.execute(select(Agent).where(Agent.id == agent_id))
    ).scalar_one_or_none()
    if not agent or getattr(agent, "deleted_at", None):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found"
        )
    if not agent.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=AGENT_PAUSED_DETAIL
        )
    return agent

@router.post("/chat/attachments", response_model=ChatAttachmentPayload)
async def upload_chat_attachment(
    request: Request,
    file: UploadFile = File(..., description="Один файл: png/jpg/jpeg/pdf/docx/xlsx/txt/md/html"),
    agent_id: str = Query(..., description="Агент, с которым говорит посетитель"),
    visitor_id: Optional[str] = Query(None, description="Посетитель-владелец"),
    session_id: Optional[str] = Query(
        None, description="Публичный id сессии-владельца; создаётся, если не передан"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Сохранить файл посетителя и вернуть строку метаданных.

    Один файл на запрос: виджет грузит по очереди — перегруз отклоняется
    своим 4xx, не валит всю пачку. Каждый отказ с причиной — без тихого drop.
    """
    agent = await _load_live_agent(db, agent_id)
    enforce_signed_visitor_identity(agent, visitor_id)

    filename = (file.filename or "").strip()
    extension = attachment_extension(filename)
    if not filename or extension not in ALLOWED_ATTACHMENT_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=UNSUPPORTED_TYPE_DETAIL
        )

    # Ленивый import: chat.router тяжёлый, не тянуть при import модуля.
    from app.modules.chat.router import (
        get_or_create_chat_session,
        resolve_public_chat_session,
    )

    # Сессия через хелперы чата: upload до первого сообщения — та же строка, что
    # создал бы первый ход; чужой `session_id` не усыновляется.
    session = None
    if session_id:
        session = await resolve_public_chat_session(db, session_id)
        if (
            not session
            or session.agent_id != agent.id
            or (session.visitor_id and session.visitor_id != (visitor_id or ""))
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=SESSION_NOT_FOUND_DETAIL
            )
    if session is None:
        session = await get_or_create_chat_session(
            agent,
            ChatRequest(
                agent_id=agent.id,
                message="attachment",
                visitor_id=visitor_id,
                session_id=session_id,
            ),
            request,
            db,
        )

    enforce_widget_origin_whitelist(agent, request)

    content = await file.read()
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=EMPTY_FILE_DETAIL
        )
    if len(content) > ATTACHMENT_MAX_FILE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=FILE_TOO_LARGE_DETAIL,
        )

    # Потолок на беседу по строкам в БД — пять прошедших не спасают шестую.
    already_stored = int(
        await db.scalar(
            select(func.count(ChatAttachment.id)).where(
                ChatAttachment.session_id == session.id
            )
        )
        or 0
    )
    if already_stored >= ATTACHMENT_MAX_FILES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=TOO_MANY_FILES_DETAIL
        )

    stored = await AttachmentService().store(
        db,
        session_db_id=session.id,
        filename=filename,
        mime=file.content_type,
        content=content,
    )
    logger.info(
        "Вложение %s сохранено для сессии %s (%s, %s байт, %s)",
        stored.id,
        session.session_id,
        stored.kind,
        stored.size_bytes,
        stored.status,
        extra={"event": "chat.attachment.stored", "session_id": session.session_id},
    )
    return _payload(stored, session.session_id)

def _payload(attachment: ChatAttachment, public_session_id: str) -> ChatAttachmentPayload:
    """Payload для клиента с ПУБЛИЧНЫМ session id посетителя.

    ``ChatAttachment.session_id`` — внутренний PK; отдача его сломала бы следующий
    ход чата и раскрыла внутренний ключ.
    """
    payload = ChatAttachmentPayload.model_validate(attachment)
    payload.session_id = public_session_id
    return payload

@router.get("/chat/attachments/{attachment_id}", response_model=ChatAttachmentPayload)
async def get_chat_attachment(
    attachment_id: str,
    request: Request,
    visitor_id: Optional[str] = Query(None, description="Посетитель-владелец"),
    db: AsyncSession = Depends(get_db),
):
    """Метаданные вложения в scope сессии-владельца.

    Нет id и чужой id — один 404; endpoint не подтверждает существование —
    как у ``/chat/messages`` для сессий.
    """
    attachment = (
        await db.execute(
            select(ChatAttachment).where(ChatAttachment.id == attachment_id)
        )
    ).scalar_one_or_none()
    if attachment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found"
        )

    session = (
        await db.execute(
            select(ChatSession).where(ChatSession.id == attachment.session_id)
        )
    ).scalar_one_or_none()
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found"
        )

    agent = (
        await db.execute(select(Agent).where(Agent.id == session.agent_id))
    ).scalar_one_or_none()
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found"
        )

    # #46: сначала gate подписанной identity (stale hash), затем ownership 404 —
    # как в `/chat/messages`.
    enforce_signed_visitor_identity(agent, visitor_id)
    if session.visitor_id and session.visitor_id != (visitor_id or ""):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found"
        )
    enforce_widget_origin_whitelist(agent, request)

    return _payload(attachment, session.session_id)
