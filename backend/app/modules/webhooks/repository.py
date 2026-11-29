"""Репозиторий исходящих webhook-доставок: без commit/rollback.

``enqueue`` добавляет строку в сессию вызывающего — commit остаётся у сценария
(Lead+Outbox, chat turn и т.д.).
"""

from __future__ import annotations

from datetime import datetime
from typing import Sequence

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.webhooks.models import WebhookDelivery


class WebhookRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, delivery: WebhookDelivery) -> None:
        self._session.add(delivery)

    async def list_pending(
        self, *, cutoff: datetime, limit: int
    ) -> Sequence[WebhookDelivery]:
        result = await self._session.execute(
            select(WebhookDelivery)
            .where(
                WebhookDelivery.status == "pending",
                or_(
                    WebhookDelivery.next_attempt_at.is_(None),
                    WebhookDelivery.next_attempt_at <= cutoff,
                ),
            )
            .order_by(
                WebhookDelivery.created_at.asc(), WebhookDelivery.id.asc()
            )
            .limit(limit)
        )
        return result.scalars().all()
