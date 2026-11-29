"""Сервис чат-сессий: создание, резолв, prechat, сериализация admin."""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional, Sequence

from fastapi import HTTPException, Request, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import logging

from app.middleware import get_request_client_ip
from app.modules.agents.exports.services import AgentService, require_agent_for_admin

logger = logging.getLogger(__name__)
Agent = Any  # duck-typed agent from AgentService
from app.modules.chat.entities import SessionListItem
from app.modules.chat.models import ChatMessage, ChatSession
from app.modules.chat.repositories.message_repository import ChatMessageRepository
from app.modules.chat.repositories.session_repository import ChatSessionRepository
from app.modules.chat.schemas import ChatRequest, SessionListResponse
from app.modules.chat.services.answer_quality import LOW_CONFIDENCE_THRESHOLD
from app.modules.chat.models.session import session_mode
from app.modules.leads.exports.services import (
    SOURCE_PRECHAT,
    LeadService,
)
from app.modules.users.exports.services import AdminPrincipal as AdminUser
from app.modules.webhooks.exports.services import enqueue_webhook

# Грубый map timezone → страна для visitor_country в admin list.
# Потребитель: SessionListItem.visitor_country; удалять нельзя без замены поля.
_TIMEZONE_COUNTRY_MAP = {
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


class ChatSessionService:
    """Сценарии вокруг ChatSession (транзакции — здесь)."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._repo = ChatSessionRepository(db)
        self._messages = ChatMessageRepository(db)
        self._agents = AgentService(db)

    async def get_or_create(
        self,
        agent: Agent,
        request: ChatRequest,
        http_request: Request,
    ) -> ChatSession:
        """Найти активную сессию или создать новую."""
        agent_id = agent.id
        session = None
        visitor_mismatch = False
        if request.session_id:
            session = await self._repo.find_active_by_agent_and_public_id(
                agent_id, request.session_id
            )
            if session and session.visitor_id and session.visitor_id != (
                request.visitor_id or ""
            ):
                visitor_mismatch = True
                session = None

        if session:
            return session

        client_ip = get_request_client_ip(http_request)
        user_agent = http_request.headers.get("User-Agent", "")

        country = (
            _TIMEZONE_COUNTRY_MAP.get(request.timezone) if request.timezone else None
        )

        requested_session_id = (
            request.session_id or f"sess_{agent_id}_{uuid.uuid4().hex[:12]}"
        )
        if visitor_mismatch:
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
        await self._repo.create(session)
        enqueue_webhook(
            self._db,
            agent,
            "session.created",
            {
                "session_id": requested_session_id,
                "visitor_id": request.visitor_id,
                "locale": request.locale,
            },
        )
        try:
            await self._db.commit()
            await self._repo.refresh(session)
        except IntegrityError:
            await self._db.rollback()
            session = await self._repo.find_active_by_agent_and_public_id(
                agent_id, requested_session_id
            )
            if not session:
                raise

        return session

    async def absorb_prechat(
        self, agent: Agent, session: ChatSession, prechat
    ) -> None:
        """Prechat → метаданные сессии и один lead (#41)."""
        name = (getattr(prechat, "name", None) or "").strip()
        email = (getattr(prechat, "email", None) or "").strip()
        if not name and not email:
            return
        try:
            await LeadService(self._db).upsert_lead(
                agent=agent,
                session=session,
                session_public_id=session.session_id,
                name=name or None,
                email=email or None,
                source=SOURCE_PRECHAT,
                commit=False,
            )
            await self._db.commit()
        except Exception as error:
            await self._db.rollback()
            logger.warning(
                "Prechat capture для сессии %s пропущен: %s",
                session.session_id,
                error,
            )

    async def resolve_public(self, session_id: str) -> Optional[ChatSession]:
        return await self._repo.resolve_public(session_id)

    async def resolve_admin(self, session_id: str) -> Optional[ChatSession]:
        return await self._repo.get_by_id(session_id)

    @staticmethod
    def serialize_admin(session: ChatSession) -> Dict[str, Any]:
        return {
            "id": session.id,
            "session_id": session.session_id,
            "visitor_id": session.visitor_id,
            "status": session.status,
            "mode": session.effective_mode,
            "human_replied_at": session.human_replied_at.isoformat()
            if session.human_replied_at
            else None,
            "message_count": session.message_count or 0,
            "created_at": session.created_at.isoformat() if session.created_at else None,
            "updated_at": session.updated_at.isoformat() if session.updated_at else None,
        }

    async def count_active_for_agent(self, agent_id: str) -> int:
        return await self._repo.count_active_for_agent(agent_id)

    async def count_visitors_for_agent(self, agent_id: str) -> int:
        return await self._repo.count_visitors_for_agent(agent_id)

    async def purge_agent_transcripts(self, agent_id: str) -> None:
        """Удалить сессии и сообщения агента (purge soft-delete)."""
        ids = await self._repo.list_ids_for_agent(agent_id)
        if ids:
            await self._messages.delete_for_sessions(ids)
        await self._repo.delete_for_agent(agent_id)

    async def get_message(self, message_id: int):
        return await self._messages.get_by_id(message_id)

    async def last_user_message(self, session_db_id: str):
        return await self._messages.last_user_message(session_db_id)

    async def preceding_user_message(self, session_db_id: str, message_id: int):
        return await self._messages.preceding_user_message(session_db_id, message_id)

    async def list_unanswered(self, **kwargs):
        return await self._messages.list_unanswered(**kwargs)

    async def get_session_row(self, session_pk: str):
        return await self._repo.get_by_id(session_pk)

    async def visible_agent_ids(self, current_user: AdminUser) -> List[str]:
        """Агенты в scope оператора (workspace или membership)."""
        if current_user.role == "super_admin":
            if not current_user.workspace_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Current admin has no workspace assigned",
                )
            return list(
                await self._agents.list_ids_in_workspace(int(current_user.workspace_id))
            )
        return list(await self._agents.list_member_agent_ids(current_user.id))

    async def delete_visitor_data(
        self,
        *,
        visitor_id: str,
        current_user: AdminUser,
    ) -> Dict[str, Any]:
        """Удалить данные посетителя в scope оператора; commit здесь."""
        from app.modules.chat.services.attachments import remove_attachment_files
        from app.modules.chat.services.visitors import (
            delete_visitor_data,
            verified_identity_email,
        )

        visitor_key = (visitor_id or "").strip()
        if not visitor_key:
            raise HTTPException(status_code=404, detail="Visitor not found")

        agent_ids = await self.visible_agent_ids(current_user)
        if not agent_ids:
            raise HTTPException(status_code=404, detail="Visitor not found")

        email = None
        for candidate in await self._agents.list_rows_by_ids(agent_ids):
            email = verified_identity_email(candidate, visitor_key)
            if email:
                break

        counts = await delete_visitor_data(
            self._db,
            visitor_id=visitor_key,
            agent_ids=agent_ids,
            email=email,
        )

        if counts["sessions"] == 0 and counts["leads"] == 0:
            await self._db.rollback()
            raise HTTPException(status_code=404, detail="Visitor not found")

        attachment_session_ids = counts.pop("attachment_session_ids", [])
        await self._db.commit()

        attachment_files = 0
        if attachment_session_ids:
            import asyncio

            attachment_files = await asyncio.to_thread(
                remove_attachment_files, attachment_session_ids
            )
        counts["attachment_files"] = attachment_files
        return counts

    async def list_for_admin(
        self,
        current_user: AdminUser,
        *,
        agent_id: Optional[str] = None,
        status_filter: Optional[str] = None,
        keyword: Optional[str] = None,
        low_confidence: bool = False,
        unanswered: bool = False,
        skip: int = 0,
        limit: int = 50,
    ) -> SessionListResponse:
        """Список сессий admin console."""
        workspace_id: Optional[int] = None
        agent_ids: Optional[Sequence[str]] = None
        if agent_id:
            await require_agent_for_admin(self._db, agent_id, current_user)
        elif current_user.role == "super_admin":
            if not current_user.workspace_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Current admin has no workspace assigned",
                )
            workspace_id = int(current_user.workspace_id)
        else:
            agent_ids = await self.visible_agent_ids(current_user)

        sessions, total = await self._repo.list_admin_filtered(
            agent_id=agent_id,
            agent_ids=agent_ids,
            workspace_id=workspace_id,
            status=status_filter,
            keyword=keyword,
            low_confidence=low_confidence,
            unanswered=unanswered,
            low_confidence_threshold=LOW_CONFIDENCE_THRESHOLD,
            skip=skip,
            limit=limit,
        )
        items: List[SessionListItem] = []
        for session in sessions:
            last_msg = await self._messages.last_content(session.id)
            items.append(
                SessionListItem(
                    id=session.id,
                    session_id=session.session_id,
                    visitor_id=session.visitor_id,
                    visitor_country=session.visitor_country,
                    visitor_city=session.visitor_city,
                    status=session.status,
                    mode=session_mode(session),
                    contact_name=session.contact_name,
                    contact_email=session.contact_email,
                    human_replied_at=session.human_replied_at,
                    message_count=session.message_count,
                    created_at=session.created_at,
                    updated_at=session.updated_at,
                    last_message=last_msg[:100] if last_msg else None,
                )
            )
        return SessionListResponse(items=items, total=total)

    async def list_admin_messages(
        self, session_id: str, current_user: AdminUser
    ) -> List[Dict[str, Any]]:
        session = await self.resolve_admin(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        await require_agent_for_admin(self._db, session.agent_id, current_user)
        messages = await self._messages.list_for_session(session.id)
        return [
            {
                "id": msg.id,
                "role": msg.role,
                "content": msg.content,
                "sources": msg.sources or [],
                "confidence": msg.confidence,
                "is_unanswered": bool(msg.is_unanswered),
                "mode": msg.mode or "ai",
                "matched_by": msg.matched_by,
                "rating": msg.rating if msg.rating is not None else 0,
                "sender_type": msg.sender_type,
                "created_at": msg.created_at.isoformat() if msg.created_at else None,
            }
            for msg in messages
        ]

    async def load_operable(
        self, session_id: str, current_user: AdminUser
    ) -> ChatSession:
        """Сессия в scope оператора; чужой workspace → тот же 404."""
        session = await self.resolve_admin(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        try:
            await require_agent_for_admin(self._db, session.agent_id, current_user)
        except HTTPException as error:
            if error.status_code in (403, 404, 410):
                raise HTTPException(status_code=404, detail="Session not found") from error
            raise
        return session

    async def takeover(self, session_id: str, current_user: AdminUser) -> ChatSession:
        """Takeover: ACL как у require_agent_for_admin (403 чужого workspace).

        В отличие от reply/release, 403 не маскируется в 404 — исторический
        контракт маршрута.
        """
        session = await self.resolve_admin(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        await require_agent_for_admin(self._db, session.agent_id, current_user)
        session.status = "taken_over"
        session.set_mode("human")
        session.updated_at = func.now()
        await self._db.commit()
        await self._repo.refresh(session)
        return session

    async def release_to_ai(self, session_id: str, current_user: AdminUser) -> ChatSession:
        session = await self.load_operable(session_id, current_user)
        session.set_mode("ai")
        if session.status == "taken_over":
            session.status = "active"
        session.updated_at = func.now()
        await self._db.commit()
        await self._repo.refresh(session)
        return session

    async def resolve(self, session_id: str, current_user: AdminUser) -> ChatSession:
        session = await self.load_operable(session_id, current_user)
        session.status = "resolved"
        session.updated_at = func.now()
        await self._db.commit()
        await self._repo.refresh(session)
        return session

    async def reopen(self, session_id: str, current_user: AdminUser) -> ChatSession:
        session = await self.load_operable(session_id, current_user)
        session.status = "active"
        session.set_mode("ai")
        session.updated_at = func.now()
        await self._db.commit()
        await self._repo.refresh(session)
        return session

    async def post_human_message(
        self,
        session: ChatSession,
        content: str,
        current_user: AdminUser,
    ) -> ChatMessage:
        """Сохранить сообщение оператора и first-reply time (#43)."""
        message = ChatMessage(
            session_id=session.id,
            role="assistant",
            content=content,
            sender_type="human",
            sender_id=str(current_user.id),
        )
        await self._messages.create(message)
        session.message_count = (session.message_count or 0) + 1
        session.updated_at = func.now()
        first_human_reply = session.mark_human_replied()
        await self._db.commit()
        await self._messages.refresh(message)
        await self._repo.refresh(session)

        if first_human_reply:
            logger.info(
                "Первый ответ оператора в сессии %s от админа %s",
                session.id,
                current_user.id,
                extra={"event": "chat.human.first_reply", "session_id": session.id},
            )

        from app.integrations.websocket import manager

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

    async def reply(
        self, session_id: str, content: str, current_user: AdminUser
    ) -> tuple[ChatMessage, ChatSession]:
        session = await self.load_operable(session_id, current_user)
        session.set_mode("human")
        message = await self.post_human_message(session, content, current_user)
        return message, session

    async def escalate_visitor(
        self,
        *,
        agent: Agent,
        session: ChatSession,
        visitor_id: str,
        reason: str,
    ) -> ChatMessage:
        """Эскалация посетителя: mode=human + system message + webhook outbox."""
        session.set_mode("human")
        escalation_text = f"escalated: {reason}" if reason else "escalated"
        message = ChatMessage(
            session_id=session.id,
            role="system",
            content=escalation_text,
            sender_type="human",
            sender_id=visitor_id,
        )
        await self._messages.create(message)
        session.message_count = (session.message_count or 0) + 1
        session.updated_at = func.now()
        enqueue_webhook(
            self._db,
            agent,
            "handoff.requested",
            {
                "session_id": session.session_id,
                "reason": reason or None,
                "visitor_id": visitor_id,
            },
        )
        await self._db.commit()
        await self._messages.refresh(message)
        return message

    async def end_by_visitor(self, session: ChatSession) -> ChatSession:
        """Посетитель закрыл чат (#75)."""
        session.status = "closed"
        session.closed_by = "visitor"
        session.updated_at = func.now()
        await self._db.commit()
        await self._repo.refresh(session)
        return session

    async def release_by_visitor(self, session: ChatSession) -> ChatSession:
        """Посетитель вернул диалог боту."""
        session.set_mode("ai")
        session.updated_at = func.now()
        await self._db.commit()
        await self._repo.refresh(session)
        return session

    async def find_open_for_visitor(
        self, agent_id: str, visitor_id: str
    ) -> Optional[ChatSession]:
        return await self._repo.find_open_by_agent_and_visitor(agent_id, visitor_id)

    async def submit_feedback(
        self,
        *,
        session: ChatSession,
        message_id: int,
        value: int,
    ) -> tuple[ChatMessage, ChatMessage]:
        """Поставить rating на user-turn ответа assistant.

        Returns:
            ``(target, assistant)`` — target несёт ``rating`` (user-turn или
            сам assistant, если предыдущего user нет).
        """
        assistant = await self._messages.get_in_session(message_id, session.id)
        if assistant is None:
            raise HTTPException(status_code=404, detail="Message not found")
        if assistant.role != "assistant":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Only assistant messages can be rated",
            )
        rated = await self._messages.preceding_user_message(session.id, assistant.id)
        target = rated if rated is not None else assistant
        target.rating = value
        await self._db.commit()
        await self._messages.refresh(target)
        return target, assistant

