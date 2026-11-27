"""Планировщик доставки webhook (#47)."""

import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.core.database import AsyncSessionLocal
from app.core.logging import safe_error_message
from app.modules.webhooks.service import drain_pending_webhooks

logger = logging.getLogger(__name__)


class WebhookDeliveryScheduler:
    """Очередь `webhook_deliveries`: POST вне request path."""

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
        logger.info(
            "Планировщик доставки webhook запущен",
            extra={"event": "scheduler.webhook.started"},
        )

    def stop(self):
        if self.running:
            self.scheduler.shutdown()
            self.running = False
            logger.info(
                "Планировщик доставки webhook остановлен",
                extra={"event": "scheduler.webhook.stopped"},
            )

    async def deliver_pending_webhooks(self) -> dict[str, int]:
        try:
            async with AsyncSessionLocal() as db:
                stats = await drain_pending_webhooks(db)
            if any(stats.values()):
                logger.info(
                    "Тик webhook: %s", stats, extra={"event": "scheduler.webhook.tick"}
                )
            return stats
        except Exception as exc:
            logger.exception(
                "Сбой тика доставки webhook: %s", safe_error_message(exc)
            )
            return {"delivered": 0, "retrying": 0, "failed": 0, "skipped": 0}


webhook_delivery_scheduler = WebhookDeliveryScheduler()
