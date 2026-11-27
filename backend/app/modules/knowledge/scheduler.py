"""Планировщики модуля Knowledge: refetch URL и очередь документов."""

import logging
import uuid
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal
from app.core.logging import safe_error_message
from app.integrations.redis.task_lock import TaskType, task_lock
from app.modules.agents.models import Agent
from app.modules.agents.repository import AgentRepository
from app.modules.knowledge.repositories import DocumentRepository, UrlRepository
from app.modules.knowledge.services.url import process_url_refetch

logger = logging.getLogger(__name__)


class URLFetchScheduler:
    """Планировщик авто-fetch URL."""

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False

    def start(self):
        if not self.running:
            self.scheduler.start()
            self.running = True
            logger.info(
                "Планировщик URL-fetch запущен",
                extra={"event": "scheduler.url_fetch.started"},
            )
            self.scheduler.add_job(
                self.check_and_fetch_urls,
                trigger=IntervalTrigger(hours=1),
                id="check_url_fetches",
                name="Check and fetch URLs periodically",
                replace_existing=True,
            )
        else:
            logger.warning("Планировщик URL-fetch уже запущен")

    def stop(self):
        if self.running:
            self.scheduler.shutdown()
            self.running = False
            logger.info(
                "Планировщик URL-fetch остановлен",
                extra={"event": "scheduler.url_fetch.stopped"},
            )

    async def check_and_fetch_urls(self):
        """Catch-all pending + агенты с enable_auto_fetch."""
        try:
            logger.info("Проверка URL, требующих повторной загрузки...")
            async with AsyncSessionLocal() as db:
                await self.fetch_never_fetched_urls(db)
                agents = await AgentRepository(db).list_with_auto_fetch()
                for agent in agents:
                    await self.fetch_agent_urls(db, agent)
        except Exception as e:
            logger.exception(
                "Ошибка в check_and_fetch_urls: %s", safe_error_message(e)
            )

    async def fetch_never_fetched_urls(self, db: AsyncSession):
        """Catch-all: pending без first fetch (независимо от enable_auto_fetch)."""
        try:
            url_sources = await UrlRepository(db).list_never_fetched()
            if not url_sources:
                logger.debug("Нет pending URL без первой загрузки")
                return
            logger.info(
                "Catch-all: загрузка %s pending URL без первой загрузки",
                len(url_sources),
                extra={
                    "event": "scheduler.url_fetch.catch_all",
                    "results_count": len(url_sources),
                },
            )
            await self._refetch_grouped_by_kb(
                self._group_ids_by_kb(url_sources), context="catch-all"
            )
        except Exception as e:
            logger.exception(
                "Ошибка в fetch_never_fetched_urls: %s", safe_error_message(e)
            )

    @staticmethod
    def _group_ids_by_kb(url_sources) -> dict[str, list[int]]:
        groups: dict[str, list[int]] = {}
        for url_source in url_sources:
            groups.setdefault(str(url_source.kb_id), []).append(url_source.id)
        return groups

    async def _refetch_grouped_by_kb(
        self, groups: dict[str, list[int]], context: str
    ) -> None:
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
            unchanged = await self.report_unchanged_urls(kb_id)
            if unchanged:
                logger.info(
                    "%s: %s из %s URL без изменений, без re-embed",
                    context,
                    len(unchanged),
                    len(ids),
                )

    async def fetch_agent_urls(self, db: AsyncSession, agent: Agent):
        """Fetch URL KB агента: список в сессии, HTTP — уже без неё."""
        try:
            if not agent.kb_id:
                logger.debug("Агент %s без привязанной KB; пропуск", agent.id)
                return
            interval_days = agent.url_fetch_interval_days or 7
            threshold_date = datetime.now(timezone.utc) - timedelta(
                days=interval_days
            )
            url_sources = await UrlRepository(db).list_due_success(
                agent.kb_id, older_than=threshold_date
            )
            if not url_sources:
                logger.debug("Нет URL для повторной загрузки в KB %s", agent.kb_id)
                return
            logger.info(
                "Найдено %s URL для повторной загрузки в KB %s (интервал: %s дн.)",
                len(url_sources),
                agent.kb_id,
                interval_days,
                extra={
                    "event": "scheduler.url_fetch.agent",
                    "agent_id": agent.id,
                    "kb_id": agent.kb_id,
                    "results_count": len(url_sources),
                },
            )
            await self._refetch_grouped_by_kb(
                self._group_ids_by_kb(url_sources),
                context=f"agent {agent.id}",
            )
        except Exception as e:
            logger.exception(
                "Ошибка fetch_agent_urls для агента %s: %s",
                agent.id,
                safe_error_message(e),
            )

    async def report_unchanged_urls(self, kb_id: str) -> list[int]:
        """URL, которые последний refetch счёл текстово идентичными."""
        from app.common import compute_item_hash
        from app.modules.knowledge.constants import url_document_filename

        async with AsyncSessionLocal() as db:
            repo = UrlRepository(db)
            rows = list(await repo.list_success_indexed(kb_id))
            unchanged: list[int] = []
            for row in rows:
                doc = await repo.get_document_by_filename(
                    kb_id, url_document_filename(row.id)
                )
                if doc is None or getattr(doc, "status", None) != "ready":
                    continue
                if getattr(doc, "item_hash", None) == compute_item_hash(row.content):
                    unchanged.append(row.id)
            return unchanged


url_fetch_scheduler = URLFetchScheduler()


class DocumentProcessingScheduler:
    """Очередь `kb_documents` (#47, two-phase upload)."""

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False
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
        logger.info(
            "Планировщик обработки документов запущен",
            extra={"event": "scheduler.document_processing.started"},
        )

    def stop(self):
        if self.running:
            self.scheduler.shutdown()
            self.running = False
            logger.info(
                "Планировщик обработки документов остановлен",
                extra={"event": "scheduler.document_processing.stopped"},
            )

    async def process_pending_documents(self) -> int:
        from app.modules.knowledge.services.documents import KbDocumentProcessor

        try:
            async with AsyncSessionLocal() as db:
                rows = list(
                    await DocumentRepository(db).find_pending_documents(
                        limit=self.batch_size
                    )
                )
        except Exception as exc:
            logger.exception(
                "Не удалось получить список pending KB-документов: %s",
                safe_error_message(exc),
            )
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
                logger.exception(
                    "Фоновая индексация документа %s не удалась: %s",
                    doc_id,
                    safe_error_message(exc),
                )
        if processed:
            logger.info(
                "Обработано %s документов KB из очереди",
                processed,
                extra={
                    "event": "scheduler.document_processing.completed",
                    "results_count": processed,
                },
            )
        return processed


document_processing_scheduler = DocumentProcessingScheduler()
