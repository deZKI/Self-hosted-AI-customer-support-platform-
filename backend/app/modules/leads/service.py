"""Захват лидов (#41): одна строка на сессию, обновляется при повторной отправке.

Две точки записи и они не должны расходиться:

* offline-форма виджета (`POST /api/v1/leads`);
* prechat — та же идентичность на сессии и upsert с `source="prechat"`.

**Идемпотентность per session.** Двойной клик, ретрай после потери ответа и
повтор с исправлениями попадают в одну строку: счётчик лидов — число посетителей,
оставивших контакты, а не HTTP-запросов. Ключ `(agent_id, session_id)`, где
`session_id` — **публичный** id виджета (как в `uq_chat_sessions_active_session`).
Без `session_id` дедупликации нет — каждый раз новая строка: не с чем совпасть.

Commit — на уровне сценария (параметр ``commit`` у upsert для Lead+Outbox).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional, Sequence

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.exports.services import require_agent_for_admin
from typing import Any
Agent = Any
from app.modules.agents.exports.services import AgentService
from typing import Any as _Any
ChatSession = _Any
from app.modules.leads.models import Lead
from app.modules.leads.repository import LeadRepository
from app.modules.users.exports.services import AdminPrincipal as AdminUser

logger = logging.getLogger(__name__)

SOURCE_OFFLINE_FORM = "offline-form"
SOURCE_PRECHAT = "prechat"
LEAD_SOURCES = frozenset({SOURCE_OFFLINE_FORM, SOURCE_PRECHAT, "trigger", "manual"})


def normalize_source(value: Optional[str]) -> str:
    """Нормализовать неизвестный source к offline-форме."""
    candidate = (value or "").strip()
    return candidate if candidate in LEAD_SOURCES else SOURCE_OFFLINE_FORM


class LeadService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repo = LeadRepository(session)
        self._agents = AgentService(session)

    @property
    def repo(self) -> LeadRepository:
        return self._repo

    async def get_public_agent(self, agent_id: str) -> Optional[Agent]:
        return await self._agents.get_row_by_id(agent_id)

    async def find_chat_session(
        self, agent_id: str, session_public_id: str
    ) -> Optional[ChatSession]:
        return await self._repo.find_chat_session(agent_id, session_public_id)

    async def upsert_lead(
        self,
        *,
        agent: Agent,
        session: Optional[ChatSession],
        session_public_id: Optional[str],
        name: Optional[str],
        email: Optional[str],
        message: Optional[str] = None,
        page_url: Optional[str] = None,
        source: str = SOURCE_OFFLINE_FORM,
        commit: bool = True,
    ) -> tuple[Lead, bool]:
        """Создать или обновить лид сессии; продублировать контакт на сессии.

        Returns:
            ``(lead, created)`` — маршрут отвечает 201 на новый захват и 200 на обновление.
            Пустые name/email при повторной отправке не затирают уже сохранённые значения.
        """
        cleaned_name = (name or "").strip() or None
        cleaned_email = (email or "").strip() or None
        cleaned_message = (message or "").strip() or None
        cleaned_page = (page_url or "").strip() or None
        cleaned_public_id = (session_public_id or "").strip() or None
        resolved_source = normalize_source(source)

        existing: Optional[Lead] = None
        if cleaned_public_id:
            existing = await self._repo.find_by_agent_and_public_session(
                agent.id, cleaned_public_id
            )

        now = datetime.now(timezone.utc)
        created = existing is None
        if existing is not None:
            if cleaned_name:
                existing.name = cleaned_name
            if cleaned_email:
                existing.email = cleaned_email
            if cleaned_message:
                existing.message = cleaned_message
            if cleaned_page:
                existing.page_url = cleaned_page
            if resolved_source in (SOURCE_OFFLINE_FORM, "trigger"):
                existing.source = resolved_source
            existing.updated_at = now
            lead = existing
        else:
            lead = Lead(
                agent_id=agent.id,
                workspace_id=getattr(agent, "workspace_id", None),
                session_id=cleaned_public_id,
                name=cleaned_name,
                email=cleaned_email,
                message=cleaned_message,
                page_url=cleaned_page,
                source=resolved_source,
                contacted=False,
                created_at=now,
                updated_at=now,
            )
            self._repo.add(lead)

        if session is not None:
            if cleaned_email:
                session.contact_email = cleaned_email
            if cleaned_name:
                session.contact_name = cleaned_name

        if commit:
            await self._session.commit()
            await self._repo.refresh(lead)
        else:
            await self._repo.flush()
        return lead, created

    async def set_contacted(self, lead: Lead, contacted: bool) -> Lead:
        lead.contacted = bool(contacted)
        lead.contacted_at = datetime.now(timezone.utc) if contacted else None
        await self._session.commit()
        await self._repo.refresh(lead)
        return lead

    async def touch_transcript_sent(
        self, session_id: str
    ) -> tuple[bool, Optional[datetime]]:
        """Захватить отправку транскрипта ровно один раз (атомарный UPDATE)."""
        claimed, stamped = await self._repo.claim_transcript_sent(session_id)
        await self._session.commit()
        return claimed, stamped

    async def release_transcript_claim(self, session_id: str) -> None:
        await self._repo.release_transcript_claim(session_id)
        await self._session.commit()

    async def list_for_operator(
        self,
        current_user: AdminUser,
        *,
        agent_id: Optional[str],
        contacted: Optional[bool],
        skip: int,
        limit: int,
    ) -> tuple[Sequence[Lead], int, int]:
        workspace_id: Optional[int] = None
        member_agent_ids: Optional[Sequence[str]] = None
        if agent_id:
            await require_agent_for_admin(self._session, agent_id, current_user)
        elif current_user.role == "super_admin":
            wid = getattr(current_user, "workspace_id", None)
            if not wid:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Current admin has no workspace assigned",
                )
            workspace_id = int(wid)
        else:
            member_agent_ids = await self._repo.list_member_agent_ids(current_user.id)
        return await self._repo.list_for_operator(
            agent_id=agent_id,
            workspace_id=workspace_id,
            member_agent_ids=member_agent_ids,
            contacted=contacted,
            skip=skip,
            limit=limit,
        )

    async def get_visible(
        self, lead_id: str, current_user: AdminUser
    ) -> Lead:
        workspace_id = None
        if current_user.role == "super_admin":
            wid = getattr(current_user, "workspace_id", None)
            if not wid:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Current admin has no workspace assigned",
                )
            workspace_id = int(wid)
        lead = await self._repo.get_visible_for_operator(
            lead_id, current_user, workspace_id
        )
        if lead is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Lead not found"
            )
        return lead
