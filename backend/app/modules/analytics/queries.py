"""Оптимизированные SQL-запросы аналитики (#45): без commit.

Чистая сборка плиток/окон — в ``service.py``; здесь только чтение строк.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional, Sequence

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.analytics.service import OUTCOMES, human_handoff_predicate
from app.modules.chat.models import ChatMessage, ChatSession
from app.modules.leads.models import Lead


class AnalyticsQueries:
    """Аналитические агрегаты по видимым agent_id."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def collect_metrics(
        self,
        agent_ids: Sequence[str],
        start: datetime,
        end: datetime,
    ) -> dict[str, Any]:
        """Все числа консоли за одно окно — только из существующих строк."""
        db = self._session
        ids = list(agent_ids) or ["__none__"]
        session_scope = (
            ChatSession.agent_id.in_(ids),
            ChatSession.created_at >= start,
            ChatSession.created_at < end,
        )
        message_scope = (
            ChatMessage.created_at >= start,
            ChatMessage.created_at < end,
        )
        assistant = ChatMessage.role == "assistant"

        async def _session_count(*extra) -> int:
            return int(
                await db.scalar(
                    select(func.count(ChatSession.id)).where(*session_scope, *extra)
                )
                or 0
            )

        async def _message_count(*extra) -> int:
            value = await db.scalar(
                select(func.count(ChatMessage.id))
                .select_from(ChatMessage)
                .join(ChatSession, ChatSession.id == ChatMessage.session_id)
                .where(ChatSession.agent_id.in_(ids), *message_scope, *extra)
            )
            return int(value or 0)

        sessions = await _session_count()
        visitors = int(
            await db.scalar(
                select(func.count(func.distinct(ChatSession.visitor_id))).where(
                    *session_scope,
                    ChatSession.visitor_id.isnot(None),
                    ChatSession.visitor_id != "",
                )
            )
            or 0
        )
        handoffs = await _session_count(human_handoff_predicate())
        conversations = int(
            await db.scalar(
                select(func.count(func.distinct(ChatSession.id)))
                .select_from(ChatSession)
                .join(ChatMessage, ChatMessage.session_id == ChatSession.id)
                .where(*session_scope, ChatMessage.role == "user")
            )
            or 0
        )
        ai_replies = await _message_count(
            assistant, func.coalesce(ChatMessage.sender_type, "") != "human"
        )
        answered = await _message_count(
            assistant, ChatMessage.is_unanswered.is_(False)
        )
        unanswered = await _message_count(
            assistant, ChatMessage.is_unanswered.is_(True)
        )
        negative_feedback = await _message_count(ChatMessage.rating == -1)
        positive_feedback = await _message_count(ChatMessage.rating == 1)
        rated = await _message_count(ChatMessage.rating.in_((1, -1)))
        avg_confidence = await db.scalar(
            select(func.avg(ChatMessage.confidence))
            .select_from(ChatMessage)
            .join(ChatSession, ChatSession.id == ChatMessage.session_id)
            .where(
                ChatSession.agent_id.in_(ids),
                *message_scope,
                assistant,
                ChatMessage.confidence.isnot(None),
            )
        )
        leads = int(
            await db.scalar(
                select(func.count(Lead.id)).where(
                    Lead.agent_id.in_(ids),
                    Lead.created_at >= start,
                    Lead.created_at < end,
                )
            )
            or 0
        )

        return {
            "sessions": sessions,
            "widget_opens": sessions,
            "conversations": conversations,
            "visitors": visitors,
            "messages": await _message_count(),
            "ai_replies": ai_replies,
            "answered": answered,
            "unanswered": unanswered,
            "handoffs": handoffs,
            "leads": leads,
            "negative_feedback": negative_feedback,
            "positive_feedback_rate": (
                round(int(positive_feedback) / int(rated), 4) if rated else 0.0
            ),
            "avg_confidence": (
                round(float(avg_confidence), 4)
                if avg_confidence is not None
                else None
            ),
        }

    async def daily_series(
        self,
        agent_ids: Sequence[str],
        start: datetime,
        end: datetime,
    ) -> list[dict[str, Any]]:
        """Одна строка CSV на каждый день окна (с нулями)."""
        db = self._session
        ids = list(agent_ids) or ["__none__"]
        day = func.date

        sessions_by_day = {
            str(row[0]): int(row[1] or 0)
            for row in (
                await db.execute(
                    select(day(ChatSession.created_at), func.count(ChatSession.id))
                    .where(
                        ChatSession.agent_id.in_(ids),
                        ChatSession.created_at >= start,
                        ChatSession.created_at < end,
                    )
                    .group_by(day(ChatSession.created_at))
                )
            ).all()
        }
        leads_by_day = {
            str(row[0]): int(row[1] or 0)
            for row in (
                await db.execute(
                    select(day(Lead.created_at), func.count(Lead.id))
                    .where(
                        Lead.agent_id.in_(ids),
                        Lead.created_at >= start,
                        Lead.created_at < end,
                    )
                    .group_by(day(Lead.created_at))
                )
            ).all()
        }

        messages_by_day: dict[str, int] = {}
        answered_by_day: dict[str, int] = {}
        unanswered_by_day: dict[str, int] = {}
        negative_by_day: dict[str, int] = {}
        confidence_by_day: dict[str, Optional[float]] = {}
        for row in (
            await db.execute(
                select(
                    day(ChatMessage.created_at),
                    func.count(ChatMessage.id),
                    func.sum(cast(ChatMessage.is_unanswered.is_(True), Integer)),
                    func.sum(cast(ChatMessage.rating == -1, Integer)),
                    func.avg(ChatMessage.confidence),
                )
                .select_from(ChatMessage)
                .join(ChatSession, ChatSession.id == ChatMessage.session_id)
                .where(
                    ChatSession.agent_id.in_(ids),
                    ChatMessage.created_at >= start,
                    ChatMessage.created_at < end,
                )
                .group_by(day(ChatMessage.created_at))
            )
        ).all():
            key = str(row[0])
            messages_by_day[key] = int(row[1] or 0)
            unanswered_by_day[key] = int(row[2] or 0)
            negative_by_day[key] = int(row[3] or 0)
            confidence_by_day[key] = (
                round(float(row[4]), 4) if row[4] is not None else None
            )
        for row in (
            await db.execute(
                select(day(ChatMessage.created_at), func.count(ChatMessage.id))
                .select_from(ChatMessage)
                .join(ChatSession, ChatSession.id == ChatMessage.session_id)
                .where(
                    ChatSession.agent_id.in_(ids),
                    ChatMessage.created_at >= start,
                    ChatMessage.created_at < end,
                    ChatMessage.role == "assistant",
                    ChatMessage.is_unanswered.is_(False),
                )
                .group_by(day(ChatMessage.created_at))
            )
        ).all():
            answered_by_day[str(row[0])] = int(row[1] or 0)

        rows: list[dict[str, Any]] = []
        cursor = start.date()
        last = (end - timedelta(microseconds=1)).date()
        while cursor <= last:
            key = cursor.isoformat()
            rows.append(
                {
                    "date": key,
                    "sessions": sessions_by_day.get(key, 0),
                    "messages": messages_by_day.get(key, 0),
                    "answered": answered_by_day.get(key, 0),
                    "unanswered": unanswered_by_day.get(key, 0),
                    "leads": leads_by_day.get(key, 0),
                    "negative_feedback": negative_by_day.get(key, 0),
                    "avg_confidence": confidence_by_day.get(key),
                }
            )
            cursor += timedelta(days=1)
        return rows

    async def outcome_split(
        self,
        agent_ids: Sequence[str],
        start: datetime,
        end: datetime,
    ) -> dict[str, Any]:
        db = self._session
        ids = list(agent_ids) or ["__none__"]
        finished = int(
            await db.scalar(
                select(func.count(ChatSession.id)).where(
                    ChatSession.agent_id.in_(ids),
                    ChatSession.created_at >= start,
                    ChatSession.created_at < end,
                    ChatSession.status.in_(("closed", "resolved")),
                )
            )
            or 0
        )
        counts = {outcome: 0 for outcome in OUTCOMES}
        for outcome, count in (
            await db.execute(
                select(ChatSession.outcome, func.count(ChatSession.id))
                .where(
                    ChatSession.agent_id.in_(ids),
                    ChatSession.created_at >= start,
                    ChatSession.created_at < end,
                    ChatSession.outcome.isnot(None),
                )
                .group_by(ChatSession.outcome)
            )
        ).all():
            if outcome in counts:
                counts[outcome] = int(count or 0)
        classified = sum(counts.values())
        return {
            **counts,
            "total": finished,
            "classified": classified,
            "unclassified": max(finished - classified, 0),
        }

    async def top_unanswered(
        self,
        agent_ids: Sequence[str],
        start: datetime,
        end: datetime,
        *,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        from sqlalchemy.orm import aliased

        from app.modules.knowledge.qa_router import normalized_question_sql

        db = self._session
        ids = list(agent_ids) or ["__none__"]
        assistant = aliased(ChatMessage)
        prior_question = (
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
        rows = (
            select(
                assistant.id.label("message_id"),
                assistant.created_at.label("created_at"),
                prior_question.label("prior_question"),
            )
            .select_from(assistant)
            .join(ChatSession, ChatSession.id == assistant.session_id)
            .where(
                ChatSession.agent_id.in_(ids),
                assistant.role == "assistant",
                assistant.is_unanswered.is_(True),
                assistant.created_at >= start,
                assistant.created_at < end,
            )
            .cte("unanswered_questions")
        )
        key = func.coalesce(
            normalized_question_sql(func.trim(rows.c.prior_question)), ""
        )
        grouped = (
            select(
                key.label("question_key"),
                func.count(rows.c.message_id).label("occurrences"),
                func.max(rows.c.message_id).label("message_id"),
                func.max(rows.c.created_at).label("last_seen"),
                func.max(rows.c.prior_question).label("sample_question"),
            )
            .group_by(key)
            .order_by(
                func.count(rows.c.message_id).desc(),
                func.max(rows.c.message_id).desc(),
            )
            .limit(limit)
        )
        return [
            {
                "question": (row.sample_question or row.question_key).strip(),
                "occurrences": int(row.occurrences or 1),
                "message_id": int(row.message_id),
                "last_seen": (
                    row.last_seen.isoformat() if row.last_seen is not None else None
                ),
            }
            for row in (await db.execute(grouped)).all()
            if row.question_key
        ]
