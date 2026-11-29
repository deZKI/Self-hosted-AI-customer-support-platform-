"""Оркестрация APScheduler: регистрация и start/stop модульных планировщиков.

Сами сценарии живут в модулях-владельцах; здесь только сборка жизненного цикла.
"""

from __future__ import annotations

import logging

from app.core.logging import log_event
# Планировщики — точки жизненного цикла app-слоя; импорт из модулей-владельцев.
from app.modules.agents.scheduler import agent_purge_scheduler
from app.modules.chat.scheduler import (
    history_cleanup_scheduler,
    outcome_classifier_scheduler,
    session_auto_close_scheduler,
)
from app.modules.knowledge.scheduler import (
    document_processing_scheduler,
    url_fetch_scheduler,
)
from app.modules.webhooks.scheduler import webhook_delivery_scheduler

logger = logging.getLogger(__name__)


async def start_all_schedulers() -> None:
    """Запустить все модульные планировщики (не в test mode)."""
    log_event(logger, logging.INFO, "Запуск планировщиков…", event="app.scheduler.start")
    url_fetch_scheduler.start()
    history_cleanup_scheduler.start()
    session_auto_close_scheduler.start()
    await agent_purge_scheduler.purge_expired_agents()
    agent_purge_scheduler.start()
    document_processing_scheduler.start()
    webhook_delivery_scheduler.start()
    outcome_classifier_scheduler.start()
    log_event(
        logger,
        logging.INFO,
        "Планировщики запущены",
        event="app.scheduler.started",
    )


def stop_all_schedulers() -> None:
    """Остановить все модульные планировщики."""
    log_event(logger, logging.INFO, "Остановка планировщиков…", event="app.scheduler.stop")
    url_fetch_scheduler.stop()
    history_cleanup_scheduler.stop()
    session_auto_close_scheduler.stop()
    agent_purge_scheduler.stop()
    document_processing_scheduler.stop()
    webhook_delivery_scheduler.stop()
    outcome_classifier_scheduler.stop()
