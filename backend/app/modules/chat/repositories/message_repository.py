"""Репозиторий ChatMessage: без commit/rollback."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional, Sequence

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.common import normalized_question_sql
from app.modules.chat.models import ChatMessage, ChatSession


class ChatMessageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, entity: ChatMessage) -> ChatMessage:
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def refresh(self, entity: ChatMessage) -> None:
        await self._session.refresh(entity)

    async def get_by_id(self, message_id: int) -> Optional[ChatMessage]:
        return await self._session.get(ChatMessage, message_id)

    async def last_user_message(
        self, session_id: str
    ) -> Optional[ChatMessage]:
        return await self._session.scalar(
            select(ChatMessage)
            .where(
                ChatMessage.session_id == session_id,
                ChatMessage.role == "user",
            )
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            .limit(1)
        )

    async def preceding_user_message(
        self, session_id: str, before_message_id: int
    ) -> Optional[ChatMessage]:
        return await self._session.scalar(
            select(ChatMessage)
            .where(
                ChatMessage.session_id == session_id,
                ChatMessage.role == "user",
                ChatMessage.id < before_message_id,
            )
            .order_by(ChatMessage.id.desc())
            .limit(1)
        )

    async def list_unanswered(
        self,
        *,
        cutoff: datetime,
        skip: int,
        limit: int,
        agent_id: Optional[str] = None,
        agent_ids: Optional[Sequence[str]] = None,
    ) -> tuple[Sequence[Any], int]:
        """Очередь триажа unanswered; область — ``agent_id`` или список ``agent_ids``.

        Скоп по workspace/членству резолвит caller (AgentRepository), здесь только Chat.
        """
        assistant = aliased(ChatMessage)
        question_sq = (
            select(ChatMessage.content)
            .where(
                ChatMessage.session_id == assistant.session_id,
                ChatMessage.role == "user",
                ChatMessage.id < assistant.id,
            )
            .order_by(ChatMessage.id.desc())
            .limit(1)
            .correlate(assistant)
            .scalar_subquery()
        )

        base = (
            select(
                assistant.id.label("message_id"),
                ChatSession.session_id.label("session_public_id"),
                ChatSession.agent_id.label("agent_id"),
                assistant.content.label("answer"),
                assistant.confidence.label("confidence"),
                assistant.created_at.label("created_at"),
                func.trim(question_sq).label("question"),
            )
            .join(ChatSession, ChatSession.id == assistant.session_id)
            .where(
                assistant.role == "assistant",
                assistant.is_unanswered.is_(True),
                assistant.created_at >= cutoff,
            )
        )
        if agent_id:
            base = base.where(ChatSession.agent_id == agent_id)
        elif agent_ids is not None:
            base = base.where(ChatSession.agent_id.in_(list(agent_ids)))

        rows_cte = base.cte("unanswered_rows")
        keyed = select(
            rows_cte,
            func.coalesce(
                normalized_question_sql(rows_cte.c.question), ""
            ).label("question_key"),
        ).cte("unanswered_keyed")

        counts = (
            select(
                keyed.c.agent_id.label("agent_id"),
                keyed.c.question_key.label("question_key"),
                func.count().label("occurrences"),
            )
            .group_by(keyed.c.agent_id, keyed.c.question_key)
            .cte("unanswered_counts")
        )

        joined = keyed.join(
            counts,
            (counts.c.agent_id == keyed.c.agent_id)
            & (counts.c.question_key == keyed.c.question_key),
        )

        total = int(
            (
                await self._session.scalar(
                    select(func.count()).select_from(joined)
                )
            )
            or 0
        )
        result = await self._session.execute(
            select(
                keyed.c.message_id,
                keyed.c.session_public_id,
                keyed.c.question,
                keyed.c.answer,
                keyed.c.confidence,
                keyed.c.created_at,
                counts.c.occurrences,
            )
            .select_from(joined)
            .order_by(keyed.c.created_at.desc(), keyed.c.message_id.desc())
            .offset(max(0, skip))
            .limit(limit)
        )
        return result.all(), total

    async def list_for_session(
        self, session_pk: str, *, ascending: bool = True
    ) -> Sequence[ChatMessage]:
        order = (
            (ChatMessage.created_at.asc(), ChatMessage.id.asc())
            if ascending
            else (ChatMessage.created_at.desc(), ChatMessage.id.desc())
        )
        result = await self._session.execute(
            select(ChatMessage)
            .where(ChatMessage.session_id == session_pk)
            .order_by(*order)
        )
        return result.scalars().all()

    async def list_ordered_by_id(self, session_pk: str) -> Sequence[ChatMessage]:
        result = await self._session.execute(
            select(ChatMessage)
            .where(ChatMessage.session_id == session_pk)
            .order_by(ChatMessage.id.asc())
        )
        return result.scalars().all()

    async def last_created_at(self, session_pk: str) -> Optional[datetime]:
        result = await self._session.execute(
            select(ChatMessage.created_at)
            .where(ChatMessage.session_id == session_pk)
            .order_by(ChatMessage.created_at.desc())
            .limit(1)
        )
        row = result.first()
        return row[0] if row else None

    async def delete_for_sessions(self, session_ids: Sequence[str]) -> None:
        if not session_ids:
            return
        await self._session.execute(
            delete(ChatMessage).where(ChatMessage.session_id.in_(list(session_ids)))
        )

    async def count_user_messages_since(
        self, session_pk: str, *, since: datetime
    ) -> int:
        result = await self._session.execute(
            select(func.count(ChatMessage.id)).where(
                ChatMessage.session_id == session_pk,
                ChatMessage.role == "user",
                ChatMessage.created_at >= since,
            )
        )
        return int(result.scalar() or 0)

    async def count_user_messages_for_agent_visitor_since(
        self,
        agent_id: str,
        *,
        since: datetime,
        visitor_id: Optional[str] = None,
        visitor_ip: Optional[str] = None,
    ) -> int:
        """Лимит RPM без session_id: по visitor_id или visitor_ip агента."""
        identity_filter = None
        if visitor_id:
            identity_filter = ChatSession.visitor_id == visitor_id
        elif visitor_ip:
            identity_filter = ChatSession.visitor_ip == visitor_ip
        if identity_filter is None:
            return 0
        result = await self._session.execute(
            select(func.count(ChatMessage.id))
            .join(ChatSession, ChatMessage.session_id == ChatSession.id)
            .where(
                ChatSession.agent_id == agent_id,
                identity_filter,
                ChatMessage.role == "user",
                ChatMessage.created_at >= since,
            )
        )
        return int(result.scalar() or 0)

    async def list_recent_for_session(
        self, session_pk: str, *, limit: int = 10
    ) -> Sequence[ChatMessage]:
        result = await self._session.execute(
            select(ChatMessage)
            .where(ChatMessage.session_id == session_pk)
            .order_by(ChatMessage.created_at.desc())
            .limit(limit)
        )
        return result.scalars().all()

    async def get_in_session(
        self, message_id: int, session_pk: str
    ) -> Optional[ChatMessage]:
        return await self._session.scalar(
            select(ChatMessage).where(
                ChatMessage.id == message_id,
                ChatMessage.session_id == session_pk,
            )
        )

    async def last_content(self, session_pk: str) -> Optional[str]:
        """Текст последнего сообщения сессии (для превью в admin list)."""
        return await self._session.scalar(
            select(ChatMessage.content)
            .where(ChatMessage.session_id == session_pk)
            .order_by(ChatMessage.created_at.desc())
            .limit(1)
        )

    async def list_after_id(
        self, session_pk: str, *, after_id: Optional[int] = None
    ) -> Sequence[ChatMessage]:
        """Сообщения сессии по возрастанию id; опционально строго после ``after_id``."""
        conditions = [ChatMessage.session_id == session_pk]
        if after_id is not None:
            conditions.append(ChatMessage.id > after_id)
        result = await self._session.execute(
            select(ChatMessage).where(*conditions).order_by(ChatMessage.id.asc())
        )
        return result.scalars().all()

