"""Вложения чата посетителя (#71) — загрузка и чтение метаданных.

Оба маршрута **публичные**, как соседи под ``/api/v1/chat``: агент живой,
whitelist origin виджета, посетитель владеет сессией файла. Admin token не читается.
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
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.agents.exports.services import AgentService
from app.modules.agents.exports.services import agent_paused_forbidden
from app.modules.agents.exports.services import (
    enforce_signed_visitor_identity,
    enforce_widget_origin_whitelist,
)
from app.modules.chat.entities import ChatAttachmentPayload
from app.modules.chat.models import ChatAttachment
from app.modules.chat.repositories import (
    ChatAttachmentRepository,
    ChatSessionRepository,
)
from app.modules.chat.schemas import (
    ATTACHMENT_MAX_FILE_BYTES,
    ATTACHMENT_MAX_FILES,
    ChatRequest,
)
from app.modules.chat.services.attachments import (
    ALLOWED_ATTACHMENT_EXTENSIONS,
    AttachmentService,
    attachment_extension,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["attachments"])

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
    agent = await AgentService(db).get_row_by_id(agent_id)
    if not agent or agent.is_deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found"
        )
    if not agent.is_active:
        raise agent_paused_forbidden()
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
    """Сохранить файл посетителя и вернуть строку метаданных."""
    agent = await _load_live_agent(db, agent_id)
    enforce_signed_visitor_identity(agent, visitor_id)

    filename = (file.filename or "").strip()
    extension = attachment_extension(filename)
    if not filename or extension not in ALLOWED_ATTACHMENT_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=UNSUPPORTED_TYPE_DETAIL
        )

    from app.modules.chat.services.sessions import ChatSessionService

    sessions = ChatSessionService(db)
    session = None
    if session_id:
        session = await sessions.resolve_public(session_id)
        if (
            not session
            or session.agent_id != agent.id
            or (session.visitor_id and session.visitor_id != (visitor_id or ""))
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=SESSION_NOT_FOUND_DETAIL
            )
    if session is None:
        session = await sessions.get_or_create(
            agent,
            ChatRequest(
                agent_id=agent.id,
                message="attachment",
                visitor_id=visitor_id,
                session_id=session_id,
            ),
            request,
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

    already_stored = await ChatAttachmentRepository(db).count_for_session(session.id)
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
    """Payload для клиента с публичным session id посетителя."""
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
    """Метаданные вложения в scope сессии-владельца."""
    attachment = await ChatAttachmentRepository(db).get_by_id(attachment_id)
    if attachment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found"
        )

    session = await ChatSessionRepository(db).get_by_id(attachment.session_id)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found"
        )

    agent = await AgentService(db).get_row_by_id(session.agent_id)
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found"
        )

    enforce_signed_visitor_identity(agent, visitor_id)
    if session.visitor_id and session.visitor_id != (visitor_id or ""):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found"
        )
    enforce_widget_origin_whitelist(agent, request)
    return _payload(attachment, session.session_id)
