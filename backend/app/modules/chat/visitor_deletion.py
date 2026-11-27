"""Удаление данных посетителя в один клик (#46) — GDPR-образный запрос.

`DELETE /admin/visitors/{visitor_id}` снимает всё, что принадлежит посетителю
на видимых агентам: транскрипты, сессии, лиды, оценки на его сообщениях.

Три решения:

* **Одна транзакция, явные DELETE.** В схеме нет ``ON DELETE CASCADE`` на этих
  таблицах (добавление переписало бы все строки при апгрейде). Сначала дети —
  лиды и сообщения, потом сессии; сбой откатывает всё — посетитель не остаётся
  «наполовину» удалённым.
* **Верификация по rowcount.** Каждый счётчик — `rowcount` того DELETE, который
  строки убрал, не pre-count между двумя запросами.
* **Scope workspace вызывающего, не посетителя.** Видимые `agent_id`; посетитель
  только в чужом workspace → 0 строк и 404 без подтверждения существования.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Sequence

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatAttachment, ChatMessage, ChatSession
from app.modules.leads.models import Lead

logger = logging.getLogger(__name__)

def _in(ids: Sequence[str]) -> list[str]:
    """Пустой `IN ()` в SQLAlchemy валиден, но явный sentinel понятнее."""
    return list(ids) or ["__no_agent__"]

async def delete_visitor_data(
    db: AsyncSession,
    *,
    visitor_id: str,
    agent_ids: Sequence[str],
    email: Optional[str] = None,
) -> Dict[str, Any]:
    """Удалить строки посетителя и вернуть счётчики.

    ``email`` — *проверенный* адрес за подписанной identity (#46). С ним снимаются
    лиды на агентах вызывающего с тем же email (offline-форма до сессии).
    Без подписи — ``email=None``, только лиды, привязанные к сессиям; произвольный
    ``visitor_id`` не должен матчить строки по строке.

    Транзакцию держит вызывающий: здесь нет commit — маршрут может добавить
    audit/webhook в ту же единицу работы.
    """
    scoped_agents = _in(agent_ids)

    session_ids = select(ChatSession.id).where(
        ChatSession.agent_id.in_(scoped_agents),
        ChatSession.visitor_id == visitor_id,
    )

    # Оценки (#41) на сообщениях посетителя — считаем до DELETE сообщений.
    # Отдельной таблицы feedback нет — голос в колонке `rating` на том же ходе.
    feedback = int(
        await db.scalar(
            select(func.count(ChatMessage.id)).where(
                ChatMessage.session_id.in_(session_ids),
                ChatMessage.rating.isnot(None),
                ChatMessage.rating != 0,
            )
        )
        or 0
    )

    # Сначала лиды — лид может ссылаться на сессию.
    lead_filter = Lead.session_id.in_(session_ids)
    if email:
        lead_filter = or_(
            lead_filter,
            and_(Lead.agent_id.in_(scoped_agents), func.lower(Lead.email) == email),
        )
    leads = (await db.execute(delete(Lead).where(lead_filter))).rowcount or 0

    # #71: вложения — строки и файлы. ID сессий до DELETE; файлы после commit у caller,
    # чтобы rollback не оставил строку без байтов на диске.
    attachment_session_ids = [
        str(row[0])
        for row in (
            await db.execute(select(ChatSession.id).where(ChatSession.id.in_(session_ids)))
        ).all()
    ]
    attachments = (
        await db.execute(
            delete(ChatAttachment).where(ChatAttachment.session_id.in_(session_ids))
        )
    ).rowcount or 0

    messages = (
        await db.execute(delete(ChatMessage).where(ChatMessage.session_id.in_(session_ids)))
    ).rowcount or 0
    sessions = (
        await db.execute(
            delete(ChatSession).where(
                ChatSession.agent_id.in_(scoped_agents),
                ChatSession.visitor_id == visitor_id,
            )
        )
    ).rowcount or 0

    logger.warning(
        "Данные посетителя удалены: sessions=%s messages=%s leads=%s feedback=%s "
        "attachments=%s agents=%s (по запросу администратора)",
        sessions,
        messages,
        leads,
        feedback,
        attachments,
        len(agent_ids),
        extra={"event": "visitor.data.deleted", "results_count": sessions},
    )

    return {
        "sessions": int(sessions),
        "messages": int(messages),
        "leads": int(leads),
        "feedback": feedback,
        "attachments": int(attachments),
        # Не счётчик: caller чистит каталоги после commit; сбой до commit не
        # удаляет байты для выживших строк.
        "attachment_session_ids": attachment_session_ids,
    }