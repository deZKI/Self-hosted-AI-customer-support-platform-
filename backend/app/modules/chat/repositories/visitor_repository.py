"""Удаление данных посетителя (#46): явные DELETE без commit.

Транзакцию держит вызывающий сценарий.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Sequence

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatAttachment, ChatMessage, ChatSession
from app.modules.leads.exports import Lead


class VisitorDataRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def delete_visitor_rows(
        self,
        *,
        visitor_id: str,
        agent_ids: Sequence[str],
        email: Optional[str] = None,
    ) -> Dict[str, Any]:
        scoped_agents = list(agent_ids) or ["__no_agent__"]
        session_ids = select(ChatSession.id).where(
            ChatSession.agent_id.in_(scoped_agents),
            ChatSession.visitor_id == visitor_id,
        )

        feedback = int(
            await self._session.scalar(
                select(func.count(ChatMessage.id)).where(
                    ChatMessage.session_id.in_(session_ids),
                    ChatMessage.rating.isnot(None),
                    ChatMessage.rating != 0,
                )
            )
            or 0
        )

        lead_filter = Lead.session_id.in_(session_ids)
        if email:
            lead_filter = or_(
                lead_filter,
                and_(
                    Lead.agent_id.in_(scoped_agents),
                    func.lower(Lead.email) == email,
                ),
            )
        leads = (
            await self._session.execute(delete(Lead).where(lead_filter))
        ).rowcount or 0

        attachment_session_ids = [
            str(row[0])
            for row in (
                await self._session.execute(
                    select(ChatSession.id).where(ChatSession.id.in_(session_ids))
                )
            ).all()
        ]
        attachments = (
            await self._session.execute(
                delete(ChatAttachment).where(
                    ChatAttachment.session_id.in_(session_ids)
                )
            )
        ).rowcount or 0

        messages = (
            await self._session.execute(
                delete(ChatMessage).where(ChatMessage.session_id.in_(session_ids))
            )
        ).rowcount or 0
        sessions = (
            await self._session.execute(
                delete(ChatSession).where(
                    ChatSession.agent_id.in_(scoped_agents),
                    ChatSession.visitor_id == visitor_id,
                )
            )
        ).rowcount or 0

        return {
            "sessions": int(sessions),
            "messages": int(messages),
            "leads": int(leads),
            "feedback": feedback,
            "attachments": int(attachments),
            "attachment_session_ids": attachment_session_ids,
        }
