"""Захват лидов (#41): одна строка на сессию, обновляется при повторной отправке.

Две точки записи и они не должны расходиться:

* offline-форма виджета (`POST /api/v1/leads`);
* prechat — та же идентичность на сессии и upsert с `source="prechat"`.

**Идемпотентность per session.** Двойной клик, ретрай после потери ответа и
повтор с исправлениями попадают в одну строку: счётчик лидов — число посетителей,
оставивших контакты, а не HTTP-запросов. Ключ `(agent_id, session_id)`, где
`session_id` — **публичный** id виджета (как в `uq_chat_sessions_active_session`).
Без `session_id` дедупликации нет — каждый раз новая строка: не с чем совпасть.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.models import Agent
from app.modules.chat.models import ChatSession
from app.modules.leads.models import Lead

logger = logging.getLogger(__name__)

SOURCE_OFFLINE_FORM = "offline-form"
SOURCE_PRECHAT = "prechat"
LEAD_SOURCES = frozenset({SOURCE_OFFLINE_FORM, SOURCE_PRECHAT, "trigger", "manual"})


def normalize_source(value: Optional[str]) -> str:
    """Нормализовать неизвестный source к offline-форме."""
    candidate = (value or "").strip()
    return candidate if candidate in LEAD_SOURCES else SOURCE_OFFLINE_FORM


async def upsert_lead(
    db: AsyncSession,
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
        existing = await db.scalar(
            select(Lead)
            .where(
                Lead.agent_id == agent.id,
                Lead.session_id == cleaned_public_id,
            )
            .order_by(Lead.created_at.asc().nulls_last(), Lead.id.asc())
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
        # Поздняя offline-форма повышает provenance prechat: посетитель оставил больше, чем имя.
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
        db.add(lead)

    if session is not None:
        # Идентичность на сессии — для email транскрипта и заголовка «кто это?» без join.
        if cleaned_email:
            session.contact_email = cleaned_email
        if cleaned_name:
            session.contact_name = cleaned_name

    if commit:
        await db.commit()
        await db.refresh(lead)
    else:
        await db.flush()
    return lead, created


async def set_contacted(db: AsyncSession, lead: Lead, contacted: bool) -> Lead:
    """Переключить отметку оператора «связались» (идемпотентно в обе стороны)."""
    lead.contacted = bool(contacted)
    lead.contacted_at = datetime.now(timezone.utc) if contacted else None
    await db.commit()
    await db.refresh(lead)
    return lead


async def touch_transcript_sent(
    db: AsyncSession, session_id: str
) -> tuple[bool, Optional[datetime]]:
    """Захватить отправку транскрипта для строки `session_id` ровно один раз.

    Guard: `UPDATE ... WHERE transcript_sent_at IS NULL`. Два конкурентных вызова
    сериализуются БД; ровно один получает `rowcount == 1`. Проигравший —
    ``(False, existing_ts)`` и не шлёт. Условный UPDATE, не read-then-write в Python
    (неатомарно между процессами).
    """
    now = datetime.now(timezone.utc)
    result = await db.execute(
        update(ChatSession)
        .where(
            ChatSession.id == session_id,
            ChatSession.transcript_sent_at.is_(None),
        )
        .values(transcript_sent_at=now)
    )
    await db.commit()
    if result.rowcount == 1:
        return True, now
    stamped = await db.scalar(
        select(ChatSession.transcript_sent_at).where(ChatSession.id == session_id)
    )
    return False, stamped


async def release_transcript_claim(db: AsyncSession, session_id: str) -> None:
    """Снять claim после сбоя отправки, чтобы оператор мог повторить.

    Только если этот запрос выиграл claim, а SMTP отказал: иначе «уже отправлено»
    навсегда для письма, которого никто не получил.
    """
    await db.execute(
        update(ChatSession)
        .where(ChatSession.id == session_id)
        .values(transcript_sent_at=None)
    )
    await db.commit()
