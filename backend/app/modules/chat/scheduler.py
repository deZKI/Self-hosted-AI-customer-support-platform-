"""Планировщики модуля Chat: очистка истории, автозакрытие, классификация исходов."""

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal
from app.core.logging import safe_error_message
from app.modules.agents.exports.services import AgentService
from app.modules.chat.services.outcome_classifier import (
    CLASSIFY_QUIET_MINUTES,
    DEFAULT_CLASSIFIER,
    OUTCOMES as OUTCOME_VALUES,
    TOPIC_MAX_CHARS,
    provider_configured,
    requires_provider,
    snapshot_from_rows,
)
from app.modules.chat.repositories import ChatMessageRepository, ChatSessionRepository
from app.modules.webhooks.exports.services import enqueue_webhook_for_agent_id

logger = logging.getLogger(__name__)


class HistoryCleanupScheduler:
    """Планировщик очистки истории чата."""

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False

    def start(self):
        if not self.running:
            self.scheduler.start()
            self.scheduler.add_job(
                self.cleanup_expired_sessions,
                trigger="cron",
                hour=3,
                minute=0,
                id="cleanup_expired_sessions",
                name="Cleanup expired chat sessions daily",
                replace_existing=True,
            )
            self.running = True
            logger.info(
                "Планировщик очистки истории запущен",
                extra={"event": "scheduler.history_cleanup.started"},
            )
        else:
            logger.warning("Планировщик очистки истории уже запущен")

    def stop(self):
        if self.running:
            self.scheduler.shutdown()
            self.running = False
            logger.info(
                "Планировщик очистки истории остановлен",
                extra={"event": "scheduler.history_cleanup.stopped"},
            )

    async def cleanup_expired_sessions(self):
        """Удаление сессий по history_days агента."""
        try:
            logger.info("Начало очистки просроченных чат-сессий...")
            async with AsyncSessionLocal() as db:
                agents = await AgentService(db).list_all()
                sessions = ChatSessionRepository(db)
                total_deleted = 0
                for agent in agents:
                    if agent.history_days <= 0:
                        continue
                    cutoff_date = datetime.now(timezone.utc) - timedelta(
                        days=agent.history_days
                    )
                    expired = await sessions.list_expired_for_agent(
                        agent.id, cutoff=cutoff_date
                    )
                    for session in expired:
                        await sessions.delete(session)
                        total_deleted += 1
                await db.commit()
                logger.info(
                    "Очистка завершена. Удалено %s просроченных сессий.",
                    total_deleted,
                    extra={
                        "event": "scheduler.history_cleanup.completed",
                        "results_count": total_deleted,
                    },
                )
        except Exception as e:
            logger.exception(
                "Ошибка в cleanup_expired_sessions: %s", safe_error_message(e)
            )


history_cleanup_scheduler = HistoryCleanupScheduler()


class SessionAutoCloseScheduler:
    """Планировщик авто-закрытия неактивных сессий."""

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False
        self.inactivity_timeout_minutes = 30

    def start(self):
        if not self.running:
            self.scheduler.start()
            self.scheduler.add_job(
                self.close_inactive_sessions,
                trigger="interval",
                minutes=5,
                id="close_inactive_sessions",
                name="Close inactive sessions",
                replace_existing=True,
            )
            self.running = True
            logger.info(
                "Планировщик автозакрытия сессий запущен",
                extra={"event": "scheduler.session_auto_close.started"},
            )

    def stop(self):
        if self.running:
            self.scheduler.shutdown()
            self.running = False
            logger.info(
                "Планировщик автозакрытия сессий остановлен",
                extra={"event": "scheduler.session_auto_close.stopped"},
            )

    async def close_inactive_sessions(self):
        try:
            async with AsyncSessionLocal() as db:
                sessions_repo = ChatSessionRepository(db)
                messages_repo = ChatMessageRepository(db)
                cutoff = datetime.now(timezone.utc) - timedelta(
                    minutes=self.inactivity_timeout_minutes
                )
                sessions = await sessions_repo.list_by_statuses(
                    ["active", "taken_over"]
                )
                closed = 0
                for session in sessions:
                    last_time = await messages_repo.last_created_at(session.id)
                    if last_time and last_time.tzinfo is None:
                        last_time = last_time.replace(tzinfo=timezone.utc)
                    if last_time:
                        should_close = last_time < cutoff
                    elif session.created_at:
                        created = session.created_at
                        if created.tzinfo is None:
                            created = created.replace(tzinfo=timezone.utc)
                        should_close = created < cutoff
                    else:
                        should_close = True
                    if should_close:
                        session.status = "closed"
                        closed += 1
                        await enqueue_webhook_for_agent_id(
                            db,
                            session.agent_id,
                            "session.closed",
                            {
                                "session_id": session.session_id,
                                "reason": "inactivity_timeout",
                            },
                        )
                await db.commit()
                if closed > 0:
                    logger.info(
                        "Автозакрыто %s неактивных сессий",
                        closed,
                        extra={
                            "event": "scheduler.session_auto_close.completed",
                            "results_count": closed,
                        },
                    )
        except Exception as e:
            logger.exception(
                "Ошибка в close_inactive_sessions: %s", safe_error_message(e)
            )


session_auto_close_scheduler = SessionAutoCloseScheduler()


class OutcomeClassifierScheduler:
    """Классификация исходов закрытых диалогов (#45)."""

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False
        self.batch_size = 50
        self.quiet_minutes = CLASSIFY_QUIET_MINUTES
        self._provider_skip_logged = False

    def start(self):
        if self.running:
            return
        self.scheduler.start()
        self.running = True
        self.scheduler.add_job(
            self.classify_pending_sessions,
            trigger=IntervalTrigger(minutes=5),
            id="classify_pending_sessions",
            name="Classify finished chat sessions",
            replace_existing=True,
        )
        logger.info(
            "Планировщик классификации исходов запущен",
            extra={"event": "scheduler.outcome_classifier.started"},
        )

    def stop(self):
        if self.running:
            self.scheduler.shutdown()
            self.running = False
            logger.info(
                "Планировщик классификации исходов остановлен",
                extra={"event": "scheduler.outcome_classifier.stopped"},
            )

    async def classify_pending_sessions(
        self, *, classifier: Optional[object] = None
    ) -> dict[str, int]:
        stats = {
            "classified": 0,
            "resolved": 0,
            "abandoned": 0,
            "escalated": 0,
            "no-answer": 0,
            "skipped": 0,
            "failed": 0,
        }
        active_classifier = classifier or DEFAULT_CLASSIFIER
        try:
            if requires_provider(active_classifier):
                if not await self._any_agent_has_provider():
                    stats["skipped"] = 1
                    if not self._provider_skip_logged:
                        self._provider_skip_logged = True
                        logger.info(
                            "Классификация исходов пропущена: ни у одного агента не настроен LLM-провайдер. "
                            "Сессии остаются с outcome=NULL и будут классифицированы после появления ключа. "
                            "Outcome classification skipped"
                        )
                    return stats
            async with AsyncSessionLocal() as db:
                stats.update(await self._classify_batch(db, active_classifier))
        except Exception as exc:
            stats["failed"] += 1
            logger.warning(
                "Пакет классификации исходов прерван и откатан: %s",
                safe_error_message(exc),
                exc_info=True,
            )
        return stats

    async def _any_agent_has_provider(self) -> bool:
        async with AsyncSessionLocal() as db:
            agents = list(await AgentService(db).list_all())
        return any(provider_configured(agent) for agent in agents)

    async def _classify_batch(
        self, db: AsyncSession, classifier
    ) -> dict[str, int]:
        sessions = ChatSessionRepository(db)
        messages = ChatMessageRepository(db)
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=self.quiet_minutes)
        rows = list(
            await sessions.list_classify_candidates(
                cutoff=cutoff, limit=self.batch_size
            )
        )
        counts = {
            "classified": 0,
            "resolved": 0,
            "abandoned": 0,
            "escalated": 0,
            "no-answer": 0,
        }
        if not rows:
            return counts
        for row in rows:
            msg_rows = list(await messages.list_ordered_by_id(row.id))
            snapshot = snapshot_from_rows(row, msg_rows)
            verdict = await classifier(snapshot)
            if verdict is None:
                continue
            outcome = verdict.outcome
            if outcome not in OUTCOME_VALUES:
                logger.warning(
                    "Классификатор вернул неизвестный outcome %r для сессии %s; строка не изменена",
                    outcome,
                    row.id,
                )
                continue
            row.outcome = outcome
            if verdict.topic:
                row.topic = verdict.topic[:TOPIC_MAX_CHARS]
            if verdict.sentiment:
                row.sentiment = verdict.sentiment
            counts["classified"] += 1
            counts[outcome] = counts.get(outcome, 0) + 1
        await db.commit()
        if counts["classified"]:
            logger.info(
                "Классифицировано %s завершённых сессий: %s",
                counts["classified"],
                {k: v for k, v in counts.items() if k != "classified" and v},
                extra={
                    "event": "scheduler.outcome_classifier.completed",
                    "results_count": counts["classified"],
                },
            )
        return counts


outcome_classifier_scheduler = OutcomeClassifierScheduler()
