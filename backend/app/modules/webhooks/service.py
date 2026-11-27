"""Исходящие webhooks вне request path (#47).

Две половины намеренно разделены:

* ``enqueue_webhook`` — **в транзакции вызывающего**: INSERT ``webhook_deliveries``
  со ``status="pending"``. Без ``httpx``, DNS, sleep. Мёртвый подписчик не тормозит
  chat, запись лида или commit индексации.
* ``drain_pending_webhooks`` — планировщик: POST тела с подписью
  ``X-Basjoo-Signature: sha256=<hmac>`` по *точным байтам*, таймаут 5 с, три попытки
  с backoff, затем ``failed``. Ограниченный batch на тик — один мёртвый endpoint
  не голодит очередь.

Секрет подписи Fernet на agent (``webhook_secret``), как ``api_key``; расшифровка
только здесь, в воркере.

Форма payload (C5)::

    {"event": "<name>", "timestamp": "<iso8601>", "agent_id": "...", "data": {...}}

Колонка ``payload`` — тело как есть; каждый retry подписывает байт-идентичный JSON.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.encryption import decrypt_api_key
from app.modules.agents.models import Agent
from app.modules.webhooks.models import WebhookDelivery

logger = logging.getLogger(__name__)

#: Имена событий в этой сборке. C5: session/lead/message.unanswered;
#: остальные — дополнения #47, не переименовывать.
WEBHOOK_EVENTS = frozenset(
    {
        "session.created",
        "session.closed",
        "message.created",
        "message.unanswered",
        "handoff.requested",
        "lead.created",
        "document.indexed",
    }
)

#: Одна POST-попытка не блокирует воркер дольше этого.
WEBHOOK_TIMEOUT_SECONDS = 5.0
#: Доставку бросают после стольких попыток (всего 3 POST).
WEBHOOK_MAX_ATTEMPTS = 3
#: Пауза до первого retry; удваивается (exponential backoff).
WEBHOOK_BACKOFF_BASE_SECONDS = 30
#: Верхняя граница доставок за один тик планировщика.
WEBHOOK_BATCH_SIZE = 50

SIGNATURE_HEADER = "X-Basjoo-Signature"

def agent_has_webhook(agent: Optional[Agent]) -> bool:
    """True, если у agent настроен endpoint для доставки."""
    return bool(getattr(agent, "webhook_url", None))

def build_payload(event: str, agent_id: str, data: dict[str, Any]) -> str:
    """Сериализовать тело доставки. Сохранённые байты = подписываемые байты."""
    if event not in WEBHOOK_EVENTS:
        raise ValueError(f"Unknown webhook event: {event}")
    return json.dumps(
        {
            "event": event,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "agent_id": agent_id,
            "data": data,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )

def sign_payload(secret: Optional[str], body: bytes) -> str:
    """Вернуть ``sha256=<hex hmac>`` для точного тела, которое уйдёт на wire."""
    key = (secret or "").encode("utf-8")
    digest = hmac.new(key, body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"

def enqueue_webhook(
    db: AsyncSession,
    agent: Optional[Agent],
    event: str,
    data: dict[str, Any],
) -> Optional[WebhookDelivery]:
    """Зарегистрировать доставку в транзакции вызывающего. Без I/O.

    Returns:
        Строка (unflushed) для теста, или ``None`` без webhook URL — обычный случай,
        без endpoint строк не пишется.
    """
    if not agent_has_webhook(agent):
        return None
    delivery = WebhookDelivery(
        agent_id=str(agent.id),
        event=event,
        payload=build_payload(event, str(agent.id), data),
        status="pending",
        attempts=0,
    )
    db.add(delivery)
    return delivery

async def enqueue_webhook_for_agent_id(
    db: AsyncSession, agent_id: Optional[str], event: str, data: dict[str, Any]
) -> Optional[WebhookDelivery]:
    """Вариант для воркера: лёгкий lookup, затем ``enqueue_webhook``.

    Фоновые задачи (индексация, auto-close) не держат строку ``Agent`` —
    один indexed read вместо устаревающей копии.
    """
    if not agent_id:
        return None
    agent = (
        await db.execute(
            select(Agent).where(Agent.id == str(agent_id)).limit(1)
        )
    ).scalar_one_or_none()
    return enqueue_webhook(db, agent, event, data)

def enqueue_lead_created(
    db: AsyncSession, agent: Optional[Agent], lead: Any
) -> Optional[WebhookDelivery]:
    """Событие `lead.created` для новой строки ``Lead`` (#47 / #41)."""
    return enqueue_webhook(
        db,
        agent,
        "lead.created",
        {
            "lead_id": str(getattr(lead, "id", "")),
            "session_id": getattr(lead, "session_id", None),
            "email": getattr(lead, "email", None),
            "name": getattr(lead, "name", None),
            "source": getattr(lead, "source", None),
        },
    )

def _backoff_deadline(attempts: int) -> datetime:
    """Время следующей попытки после *n*-й неудачи (с 1)."""
    delay = WEBHOOK_BACKOFF_BASE_SECONDS * (2 ** max(attempts - 1, 0))
    return datetime.now(timezone.utc) + timedelta(seconds=delay)

async def _post(
    url: str, body: bytes, secret: Optional[str]
) -> None:
    """Один подписанный POST. Исключение при не-2xx или сбое транспорта."""
    headers = {
        "Content-Type": "application/json",
        SIGNATURE_HEADER: sign_payload(secret, body),
    }
    async with httpx.AsyncClient(timeout=WEBHOOK_TIMEOUT_SECONDS) as client:
        response = await client.post(url, content=body, headers=headers)
        response.raise_for_status()

async def drain_pending_webhooks(
    db: AsyncSession,
    limit: int = WEBHOOK_BATCH_SIZE,
    now: Optional[datetime] = None,
) -> dict[str, int]:
    """Отправить ограниченный batch pending-строк. Счётчики по исходам.

    ``now`` для тестов backoff без sleep. Ошибки только на строке
    (`last_error`, `attempts`, `next_attempt_at`), не raise — webhook не валит тик
    планировщика для остальной очереди.
    """
    cutoff = now or datetime.now(timezone.utc)
    # Один процесс планировщика на очередь; без блокировки строк второй воркер
    # доставит то же событие дважды.
    rows = list(
        (
            await db.execute(
                select(WebhookDelivery)
                .where(
                    WebhookDelivery.status == "pending",
                    or_(
                        WebhookDelivery.next_attempt_at.is_(None),
                        WebhookDelivery.next_attempt_at <= cutoff,
                    ),
                )
                .order_by(WebhookDelivery.created_at.asc(), WebhookDelivery.id.asc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )

    stats = {"delivered": 0, "retrying": 0, "failed": 0, "skipped": 0}
    if not rows:
        return stats

    agent_ids = {row.agent_id for row in rows}
    agents = {
        agent.id: agent
        for agent in (
            await db.execute(select(Agent).where(Agent.id.in_(agent_ids)))
        )
        .scalars()
        .all()
    }

    for row in rows:
        agent = agents.get(row.agent_id)
        url = getattr(agent, "webhook_url", None) if agent else None
        if not url:
            # Endpoint сняли между enqueue и доставкой (или unbind agent).
            # Бесконечный retry — утечка.
            row.status = "failed"
            row.last_error = "Agent has no webhook endpoint configured"
            stats["failed"] += 1
            continue

        secret = decrypt_api_key(getattr(agent, "webhook_secret", None))
        body = str(row.payload or "").encode("utf-8")
        try:
            await _post(url, body, secret)
        except Exception as exc:  # noqa: BLE001 - recorded on the row, never re-raised
            row.attempts = int(row.attempts or 0) + 1
            row.last_error = _bounded(str(exc))
            if row.attempts >= WEBHOOK_MAX_ATTEMPTS:
                row.status = "failed"
                stats["failed"] += 1
                logger.warning(
                    "Доставка webhook %s окончательно не удалась после %s попыток: %s",
                    row.event,
                    row.attempts,
                    row.last_error,
                    extra={"event": "webhook.delivery.failed", "attempt": row.attempts},
                )
            else:
                row.next_attempt_at = _backoff_deadline(row.attempts)
                stats["retrying"] += 1
                logger.info(
                    "Попытка доставки webhook %s #%s не удалась, повтор: %s",
                    row.event,
                    row.attempts,
                    row.last_error,
                    extra={"event": "webhook.delivery.retry", "attempt": row.attempts},
                )
        else:
            row.status = "delivered"
            row.delivered_at = datetime.now(timezone.utc)
            row.last_error = None
            stats["delivered"] += 1

    await db.commit()
    return stats

def _bounded(message: str, limit: int = 500) -> str:
    return " ".join(str(message or "").split())[:limit]
