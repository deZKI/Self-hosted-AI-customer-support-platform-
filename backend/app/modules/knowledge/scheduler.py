"""Сервис планировщика периодических задач"""

import logging

from app.core.logging import safe_error_message
import uuid
from typing import Optional
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from datetime import datetime, timedelta, timezone
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, delete, or_

from app.core.database import AsyncSessionLocal
from app.modules.agents.models import Agent, AgentMember
from app.modules.chat.models import ChatMessage, ChatSession
from app.modules.knowledge.models import KbDocument, URLSource
from app.modules.workspaces.models import Workspace, WorkspaceQuota
from app.modules.chat.outcome_classifier import (
    CLASSIFY_QUIET_MINUTES,
    DEFAULT_CLASSIFIER,
    OUTCOMES as OUTCOME_VALUES,
    TOPIC_MAX_CHARS,
    classify_candidates_query,
    provider_configured,
    requires_provider,
    snapshot_from_rows,
)
from app.integrations.redis.task_lock import task_lock, TaskType
from app.modules.knowledge.url_service import process_url_refetch
from app.modules.webhooks.service import (
    drain_pending_webhooks,
    enqueue_webhook_for_agent_id,
)

logger = logging.getLogger(__name__)


def as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if not dt:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class URLFetchScheduler:
    """Планировщик авто-fetch URL"""

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False

    def start(self):
        """Запустить планировщик"""
        if not self.running:
            self.scheduler.start()
            self.running = True
            logger.info("Планировщик URL-fetch запущен", extra={"event": "scheduler.url_fetch.started"})

            # Периодическая проверка
            self.scheduler.add_job(
                self.check_and_fetch_urls,
                trigger=IntervalTrigger(hours=1),  # Раз в час
                id="check_url_fetches",
                name="Check and fetch URLs periodically",
                replace_existing=True,
            )
        else:
            logger.warning("Планировщик URL-fetch уже запущен")

    def stop(self):
        """Остановить планировщик"""
        if self.running:
            self.scheduler.shutdown()
            self.running = False
            logger.info("Планировщик URL-fetch остановлен", extra={"event": "scheduler.url_fetch.stopped"})

    async def check_and_fetch_urls(self):
        """Проверить и fetch URL, которым нужно обновление.

        Логика:
        1. все «никогда не fetch'ились, всё ещё pending» URL (независимо от enable_auto_fetch);
        2. все Agent с авто-fetch и привязанной KB;
        3. для каждого Agent — URL-источники его KB;
        4. если last_fetch_at старше интервала в днях — повторный fetch.
        """
        try:
            logger.info("Проверка URL, требующих повторной загрузки...")

            async with AsyncSessionLocal() as db:
                await self.fetch_never_fetched_urls(db)

                # Агенты с включённым авто-fetch
                result = await db.execute(
                    select(Agent).where(Agent.enable_auto_fetch == True)
                )
                agents = result.scalars().all()

                for agent in agents:
                    await self.fetch_agent_urls(db, agent)

        except Exception as e:
            logger.exception("Ошибка в check_and_fetch_urls: %s", safe_error_message(e))

    async def fetch_never_fetched_urls(self, db: AsyncSession):
        """Catch-all: fetch всех URL, которые ещё ни разу не fetch'ились.

        Строка ``pending`` с ``last_fetch_at IS NULL`` — создана, но fetch не
        стартовал (сид не взял lock, процесс умер между commit и background task).
        Намеренно независимо от ``enable_auto_fetch``: вечно неиндексированный
        контент — не «настройка».

        ``failed`` здесь НЕ ретраим; оператор жмёт «пересобрать индекс».
        """
        try:
            result = await db.execute(
                select(URLSource).where(
                    URLSource.status == "pending",
                    URLSource.last_fetch_at.is_(None),
                )
            )
            url_sources = result.scalars().all()

            if not url_sources:
                logger.debug("Нет pending URL без первой загрузки")
                return

            logger.info(
                "Catch-all: загрузка %s pending URL без первой загрузки",
                len(url_sources),
                extra={"event": "scheduler.url_fetch.catch_all", "results_count": len(url_sources)},
            )

            await self._refetch_grouped_by_kb(
                self._group_ids_by_kb(url_sources), context="catch-all"
            )

        except Exception as e:
            logger.exception("Ошибка в fetch_never_fetched_urls: %s", safe_error_message(e))

    @staticmethod
    def _group_ids_by_kb(url_sources) -> dict[str, list[int]]:
        """Сгруппировать id строк URL по KB (одна job refetch на KB, не на строку)."""
        groups: dict[str, list[int]] = {}
        for url_source in url_sources:
            groups.setdefault(str(url_source.kb_id), []).append(url_source.id)
        return groups

    async def _refetch_grouped_by_kb(
        self, groups: dict[str, list[int]], context: str
    ) -> None:
        """Реальный ingest один раз на KB под task lock этой KB.

        ``process_url_refetch`` создаёт KbDocument, chunks, embed и upsert в Qdrant —
        одна только запись текста (как раньше) оставляла KB без retrieval.
        """
        for kb_id, ids in groups.items():
            job_id = f"sched_refetch_{kb_id}_{uuid.uuid4().hex[:8]}"
            acquired, err = await task_lock.acquire_task(
                kb_id, TaskType.URL_REFETCH, job_id
            )
            if not acquired:
                logger.info(
                    "%s: блокировка занята для KB %s (%s), пропуск цикла",
                    context,
                    kb_id,
                    err,
                )
                continue
            await process_url_refetch(
                kb_id=kb_id,
                url_ids=ids,
                force=False,
                job_id=job_id,
                source_agent_id=None,
            )
            # #47: отчёт о пропущенных diff'ом URL — тихий refetch виден в логах.
            unchanged = await self.report_unchanged_urls(kb_id)
            if unchanged:
                logger.info(
                    "%s: %s из %s URL без изменений, без re-embed",
                    context,
                    len(unchanged),
                    len(ids),
                )

    async def fetch_agent_urls(self, db: AsyncSession, agent: Agent):
        """Fetch URL KB агента: список читаем в сессии, HTTP — уже без неё"""
        try:
            if not agent.kb_id:
                logger.debug("Агент %s без привязанной KB; пропуск", agent.id)
                return

            interval_days = agent.url_fetch_interval_days or 7
            threshold_date = datetime.now(timezone.utc) - timedelta(days=interval_days)

            result = await db.execute(
                select(URLSource).where(
                    and_(
                        URLSource.kb_id == agent.kb_id,
                        URLSource.status == "success",
                        (
                            (URLSource.last_fetch_at < threshold_date)
                            | (URLSource.last_fetch_at.is_(None))
                        ),
                    )
                )
            )
            url_sources = result.scalars().all()

            if not url_sources:
                logger.debug("Нет URL для повторной загрузки в KB %s", agent.kb_id)
                return

            logger.info(
                "Найдено %s URL для повторной загрузки в KB %s (интервал: %s дн.)",
                len(url_sources),
                agent.kb_id,
                interval_days,
                extra={"event": "scheduler.url_fetch.agent", "agent_id": agent.id, "kb_id": agent.kb_id, "results_count": len(url_sources)},
            )

            await self._refetch_grouped_by_kb(
                self._group_ids_by_kb(url_sources),
                context=f"agent {agent.id}",
            )

        except Exception as e:
            logger.exception("Ошибка fetch_agent_urls для агента %s: %s", agent.id, safe_error_message(e))

    async def report_unchanged_urls(self, kb_id: str) -> list[int]:
        """Строки URL, которые последний refetch сочёл текстово идентичными (без re-embed).

        Только уже сохранённое состояние: `success`, документ `ready`, `item_hash`
        совпадает с текстом *после нормализации*. Без повторного fetch/embed —
        безопасно в том же тике, что только что refetch'ил.
        """
        from app.modules.knowledge.models import compute_item_hash
        from app.modules.knowledge.url_service import url_document_filename

        async with AsyncSessionLocal() as db:
            rows = list(
                (
                    await db.execute(
                        select(URLSource).where(
                            URLSource.kb_id == kb_id,
                            URLSource.status == "success",
                            URLSource.is_indexed == True,
                        )
                    )
                )
                .scalars()
                .all()
            )
            unchanged: list[int] = []
            for row in rows:
                doc = await db.scalar(
                    select(KbDocument).where(
                        KbDocument.kb_id == kb_id,
                        KbDocument.filename == url_document_filename(row.id),
                    )
                )
                if doc is None or getattr(doc, "status", None) != "ready":
                    continue
                if getattr(doc, "item_hash", None) == compute_item_hash(row.content):
                    unchanged.append(row.id)
            return unchanged

# Глобальный экземпляр
url_fetch_scheduler = URLFetchScheduler()


class HistoryCleanupScheduler:
    """Планировщик очистки истории"""

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False

    def start(self):
        """Запустить планировщик"""
        if not self.running:
            self.scheduler.start()
            # Ежедневная очистка (в 03:00)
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
            logger.info("Планировщик очистки истории запущен", extra={"event": "scheduler.history_cleanup.started"})
        else:
            logger.warning("Планировщик очистки истории уже запущен")

    def stop(self):
        """Остановить планировщик"""
        if self.running:
            self.scheduler.shutdown()
            self.running = False
            logger.info("Планировщик очистки истории остановлен", extra={"event": "scheduler.history_cleanup.stopped"})

    async def cleanup_expired_sessions(self):
        """Очистить просроченные чат-сессии.

        Удаление по history_days агента.
        """
        from app.modules.chat.models import ChatSession

        try:
            logger.info("Начало очистки просроченных чат-сессий...")

            async with AsyncSessionLocal() as db:
                # Все Agent и их history_days
                result = await db.execute(select(Agent))
                agents = result.scalars().all()

                total_deleted = 0

                for agent in agents:
                    if agent.history_days <= 0:
                        continue  # Пропуск Agent без очистки истории

                    cutoff_date = datetime.now(timezone.utc) - timedelta(
                        days=agent.history_days
                    )

                    # Просроченные сессии (по updated_at — точнее активность)
                    expired_result = await db.execute(
                        select(ChatSession).where(
                            and_(
                                ChatSession.agent_id == agent.id,
                                or_(
                                    ChatSession.updated_at < cutoff_date,
                                    and_(
                                        ChatSession.updated_at.is_(None),
                                        ChatSession.created_at < cutoff_date,
                                    ),
                                ),
                            )
                        )
                    )
                    expired_sessions = expired_result.scalars().all()

                    for session in expired_sessions:
                        # Удаление сессий (сообщения — cascade)
                        await db.delete(session)
                        total_deleted += 1

                await db.commit()
                logger.info(
                    "Очистка завершена. Удалено %s просроченных сессий.",
                    total_deleted,
                    extra={"event": "scheduler.history_cleanup.completed", "results_count": total_deleted},
                )

        except Exception as e:
            logger.exception("Ошибка в cleanup_expired_sessions: %s", safe_error_message(e))


# Глобальный экземпляр
history_cleanup_scheduler = HistoryCleanupScheduler()


class SessionAutoCloseScheduler:
    """Планировщик авто-закрытия сессий"""

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False
        self.inactivity_timeout_minutes = 30  # Авто-закрытие после 30 мин бездействия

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
            logger.info("Планировщик автозакрытия сессий запущен", extra={"event": "scheduler.session_auto_close.started"})

    def stop(self):
        if self.running:
            self.scheduler.shutdown()
            self.running = False
            logger.info("Планировщик автозакрытия сессий остановлен", extra={"event": "scheduler.session_auto_close.stopped"})

    async def close_inactive_sessions(self):
        """Закрыть сессии без активности"""
        from app.modules.chat.models import ChatSession, ChatMessage

        try:
            async with AsyncSessionLocal() as db:
                cutoff = datetime.now(timezone.utc) - timedelta(
                    minutes=self.inactivity_timeout_minutes
                )

                result = await db.execute(
                    select(ChatSession).where(
                        ChatSession.status.in_(["active", "taken_over"])
                    )
                )
                sessions = result.scalars().all()

                closed = 0
                for session in sessions:
                    last_msg = await db.execute(
                        select(ChatMessage.created_at)
                        .where(ChatMessage.session_id == session.id)
                        .order_by(ChatMessage.created_at.desc())
                        .limit(1)
                    )
                    last_time = last_msg.scalar_one_or_none()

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
                        # #47: контракт C5 — `session.closed`; автозакрытие
                        # ставит webhook в той же транзакции.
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
                        extra={"event": "scheduler.session_auto_close.completed", "results_count": closed},
                    )
        except Exception as e:
            logger.exception("Ошибка в close_inactive_sessions: %s", safe_error_message(e))


session_auto_close_scheduler = SessionAutoCloseScheduler()


class AgentPurgeScheduler:
    """Безвозвратно удаляет агентов после истечения окна восстановления."""

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False

    def start(self):
        if self.running:
            return
        self.scheduler.start()
        self.running = True
        self.scheduler.add_job(
            self.purge_expired_agents,
            trigger=IntervalTrigger(hours=24),
            id="purge_expired_agents",
            name="Purge expired soft-deleted agents",
            replace_existing=True,
        )

    def stop(self):
        if self.running:
            self.scheduler.shutdown()
            self.running = False

    async def purge_expired_agents(self):
        now = datetime.now(timezone.utc)
        async with AsyncSessionLocal() as db:
            result = await db.execute(
                select(Agent).where(Agent.purge_after.is_not(None))
            )
            agents = [
                agent
                for agent in result.scalars().all()
                if as_utc(agent.purge_after) and as_utc(agent.purge_after) <= now
            ]
            for agent in agents:
                await self._purge_agent(db, agent)
            await db.commit()

    async def _purge_agent(self, db: AsyncSession, agent: Agent):
        session_ids = await db.execute(
            select(ChatSession.id).where(ChatSession.agent_id == agent.id)
        )
        ids = [row[0] for row in session_ids.all()]
        if ids:
            await db.execute(delete(ChatMessage).where(ChatMessage.session_id.in_(ids)))
        await db.execute(delete(ChatSession).where(ChatSession.agent_id == agent.id))
        # URL и документы — у KB, она переживает агента.
        await db.execute(delete(AgentMember).where(AgentMember.agent_id == agent.id))
        workspace_id = agent.workspace_id
        await db.delete(agent)
        await db.execute(
            delete(WorkspaceQuota).where(WorkspaceQuota.workspace_id == workspace_id)
        )
        await db.execute(delete(Workspace).where(Workspace.id == workspace_id))


agent_purge_scheduler = AgentPurgeScheduler()

class WebhookDeliveryScheduler:
    """Очередь `webhook_deliveries` (#47).

    Вторая половина правила «сбой webhook не должен тормозить chat»: запрос только
    INSERT `pending`, реальный POST — здесь, вне request path, ограниченными пакетами.
    """

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False

    def start(self):
        if self.running:
            return
        self.scheduler.start()
        self.running = True
        self.scheduler.add_job(
            self.deliver_pending_webhooks,
            trigger=IntervalTrigger(seconds=30),
            id="deliver_pending_webhooks",
            name="Deliver queued webhook deliveries",
            replace_existing=True,
        )
        logger.info("Планировщик доставки webhook запущен", extra={"event": "scheduler.webhook.started"})

    def stop(self):
        if self.running:
            self.scheduler.shutdown()
            self.running = False
            logger.info("Планировщик доставки webhook остановлен", extra={"event": "scheduler.webhook.stopped"})

    async def deliver_pending_webhooks(self) -> dict[str, int]:
        """Один ограниченный тик; не бросает исключения: мёртвый подписчик ≠ outage."""
        try:
            async with AsyncSessionLocal() as db:
                stats = await drain_pending_webhooks(db)
            if any(stats.values()):
                logger.info("Тик webhook: %s", stats, extra={"event": "scheduler.webhook.tick"})
            return stats
        except Exception as exc:
            logger.exception("Сбой тика доставки webhook: %s", safe_error_message(exc))
            return {"delivered": 0, "retrying": 0, "failed": 0, "skipped": 0}

webhook_delivery_scheduler = WebhookDeliveryScheduler()

class DocumentProcessingScheduler:
    """Очередь строк `kb_documents` (#47, фаза 2 two-phase upload).

    `files:upload` только байты и строка; parse → chunk → embed → index здесь —
    upload 20 MB не занимает API worker. Подхватываем и зависшие в `processing`:
    поэтому persist `processing_stage`, а не `BackgroundTasks`, умирающие с запросом.
    """

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False
        #: Ограничение: огромный backlog не монополизирует тик.
        self.batch_size = 10

    def start(self):
        if self.running:
            return
        self.scheduler.start()
        self.running = True
        self.scheduler.add_job(
            self.process_pending_documents,
            trigger=IntervalTrigger(seconds=15),
            id="process_pending_documents",
            name="Process uploaded KB documents",
            replace_existing=True,
        )
        logger.info("Планировщик обработки документов запущен", extra={"event": "scheduler.document_processing.started"})

    def stop(self):
        if self.running:
            self.scheduler.shutdown()
            self.running = False
            logger.info("Планировщик обработки документов остановлен", extra={"event": "scheduler.document_processing.stopped"})

    async def process_pending_documents(self) -> int:
        """Обработать не более `batch_size` строк очереди. Returns: сколько выполнено."""
        from app.modules.knowledge.document_processor import KbDocumentProcessor

        try:
            async with AsyncSessionLocal() as db:
                rows = list(
                    (
                        await db.execute(
                            select(KbDocument.id, KbDocument.kb_id)
                            .where(
                                KbDocument.status.in_(["pending", "processing"]),
                                KbDocument.storage_path.isnot(None),
                                # `uploaded` — маркер очереди после upload; «принято,
                                # воркер ещё не взял». В process_document сразу
                                # `parsing`, поэтому строка, уже в работе (reset,
                                # BackgroundTasks, прошлый тик), не подхватывается снова.
                                KbDocument.processing_stage == "uploaded",
                            )
                            .order_by(KbDocument.created_at.asc())
                            .limit(self.batch_size)
                        )
                    ).all()
                )
        except Exception as exc:
            logger.exception("Не удалось получить список pending KB-документов: %s", safe_error_message(exc))
            return 0

        if not rows:
            return 0

        processor = KbDocumentProcessor()
        processed = 0
        for doc_id, kb_id in rows:
            try:
                await processor.process_document(str(doc_id), str(kb_id))
                processed += 1
            except Exception as exc:
                # process_document сам пишет failure; здесь запасной случай (KB исчезла mid-pass).
                logger.exception("Фоновая индексация документа %s не удалась: %s", doc_id, safe_error_message(exc))
        if processed:
            logger.info(
                "Обработано %s документов KB из очереди",
                processed,
                extra={"event": "scheduler.document_processing.completed", "results_count": processed},
            )
        return processed

document_processing_scheduler = DocumentProcessingScheduler()

class OutcomeClassifierScheduler:
    """«Чем закончились эти диалоги?» (#45).

    Жёсткое правило: **сбой классификатора никогда не влияет на live chat**.
    Три свойства (покрыты `tests/test_outcome_classifier.py`):

    1. Не на request path: из `api/` не вызывается; только планировщик; *читает*
       `chat_sessions` в `closed`/`resolved` после тишины `CLASSIFY_QUIET_MINUTES`.
    2. Своя транзакция: пакет в отдельном `AsyncSessionLocal`, commit в конце;
       исключение откатывает пакет целиком — нет полузаписи и нет записей в chat.
    3. Глотает всё: `classify_pending` ловит, логирует, откатывает, возвращает счётчик;
       тик для job runner всегда нормальный. Без inline-retry — следующий тик снова видит `NULL`.

    `classifier` инжектируется (async callable) — тесты подставляют падающий без LLM.
    Дефолт детерминированный; model-backed с `requires_provider = True` —
    агент без провайдера пропускается одной строкой лога, не exception на тик.
    """

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False
        #: Backlog не монополизирует тик/транзакцию.
        self.batch_size = 50
        self.quiet_minutes = CLASSIFY_QUIET_MINUTES
        #: Один раз за процесс при пропуске provider-gated классификатора —
        #: без спама в лог каждые 5 минут на install без ключа.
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
        logger.info("Планировщик классификации исходов запущен", extra={"event": "scheduler.outcome_classifier.started"})

    def stop(self):
        if self.running:
            self.scheduler.shutdown()
            self.running = False
            logger.info("Планировщик классификации исходов остановлен", extra={"event": "scheduler.outcome_classifier.stopped"})

    async def classify_pending_sessions(
        self, *, classifier: Optional[object] = None
    ) -> dict[str, int]:
        """Один тик; не бросает исключения: сломанный классификатор ≠ outage.

        Returns:
            Счётчики по outcome плюс ``skipped`` (нет провайдера) и ``failed`` (откат пакета)
            — для assert в тестах по артефакту, а не «ничего не упало».
        """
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
            # Своя транзакция на пакет: при исключении откат только этого batch.
            async with AsyncSessionLocal() as db:
                stats.update(await self._classify_batch(db, active_classifier))
        except Exception as exc:  # containment — суть контракта
            stats["failed"] += 1
            logger.warning(
                "Пакет классификации исходов прерван и откатан: %s",
                safe_error_message(exc),
                exc_info=True,
            )
        return stats

    async def _any_agent_has_provider(self) -> bool:
        async with AsyncSessionLocal() as db:
            agents = list((await db.execute(select(Agent))).scalars().all())
        return any(provider_configured(agent) for agent in agents)

    async def _classify_batch(
        self, db: AsyncSession, classifier
    ) -> dict[str, int]:
        """Прочитать пакет, классифицировать каждую строку, записать вердикты, commit."""
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=self.quiet_minutes)
        rows = list(
            (
                await db.execute(
                    classify_candidates_query(cutoff, self.batch_size)
                )
            )
            .scalars()
            .all()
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
            messages = list(
                (
                    await db.execute(
                        select(ChatMessage)
                        .where(ChatMessage.session_id == row.id)
                        .order_by(ChatMessage.id.asc())
                    )
                )
                .scalars()
                .all()
            )
            snapshot = snapshot_from_rows(row, messages)
            # Классификатор до записи: при raise откат batch, строка не тронута.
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
                extra={"event": "scheduler.outcome_classifier.completed", "results_count": counts["classified"]},
            )
        return counts

outcome_classifier_scheduler = OutcomeClassifierScheduler()
