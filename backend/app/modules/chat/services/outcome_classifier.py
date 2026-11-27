"""Асинхронная классификация исхода (#45) — почему live-чат не страдает.

Консоли нужно знать, чем кончились закрытые беседы: ``resolved``, ``abandoned``,
``escalated``, ``no-answer``. Это отложенная работа, не request-path посетителя —
только тик планировщика:

* читает **только** ``closed`` / ``resolved`` с тишиной ≥ ``CLASSIFY_QUIET_MINUTES`` —
  активные сессии не трогает;
* своя транзакция ``AsyncSessionLocal`` на батч — сбой откатывает только его,
  не чат и не держит connection;
* сбои ловятся здесь, тик завершается нормально — классификатор не валит запрос,
  не ретраит inline, не портит строку сессии;
* классификатор — **plain callable** (`Classifier`); тест может подставить raising
  и проверить изоляцию.

Штатный классификатор детерминированный, без модели: исход из строк, что уже пишет
чат (ответ человека, unanswered, был ли ответ вообще). Деплой с моделью подставляет
async callable с `Classification` и ``requires_provider = True`` — при отсутствии
провайдера пропуск с одним логом, без traceback на каждый тик. Отсюда default
без LLM: свежая установка классифицирует с первого дня.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Awaitable, Callable, Optional, Sequence

from sqlalchemy import or_, select

from app.modules.agents.exports import Agent
from app.modules.chat.models import ChatMessage, ChatSession
from app.modules.chat.services.answer_quality import normalize_text

logger = logging.getLogger(__name__)

#: Тишина сессии перед решением исхода (~30 мин по issue).
CLASSIFY_QUIET_MINUTES = 30

#: Только эти status для классификации. `active`/`taken_over`/`paused` — в процессе;
#: `closed` (idle), `resolved` (оператор) — завершены.
CLASSIFIABLE_STATUSES: tuple[str, ...] = ("closed", "resolved")

#: `topic` — строка отображения на сессии.
TOPIC_MAX_CHARS = 100


@dataclass(frozen=True)
class SessionSnapshot:
    """Всё, что классификатору разрешено видеть — снимок до вызова.

    Frozen value object: классификатор не лезет в сессию/БД и не оставляет
    грязную транзакцию при raise.
    """

    session_db_id: str
    agent_id: str
    status: str
    mode: str
    human_replied_at: Optional[datetime]
    message_count: int
    #: ``visitor`` при End chat (#75), NULL при idle-sweep/операторе. Сигнал
    #: посетителя — evidence, не таймаут.
    closed_by: Optional[str] = None
    #: ``(role, content, is_unanswered, sender_type)`` в хронологическом порядке.
    messages: tuple[tuple[str, str, bool, Optional[str]], ...] = field(default=())

    @property
    def user_messages(self) -> list[str]:
        return [content for role, content, _u, _s in self.messages if role == "user"]

    @property
    def assistant_messages(self) -> list[tuple[str, bool, Optional[str]]]:
        return [
            (content, unanswered, sender)
            for role, content, unanswered, sender in self.messages
            if role == "assistant"
        ]


@dataclass(frozen=True)
class Classification:
    """Вердикт классификатора. Кроме `outcome` все поля опциональны."""

    outcome: str
    topic: Optional[str] = None
    sentiment: Optional[str] = None


#: Callable: snapshot на вход, вердикт (или None «не трогать») на выход.
Classifier = Callable[[SessionSnapshot], Awaitable[Optional[Classification]]]

OUTCOMES: tuple[str, ...] = ("resolved", "abandoned", "escalated", "no-answer")


def derive_topic(snapshot: SessionSnapshot) -> Optional[str]:
    """Первый осмысленный вопрос посетителя, обрезанный — тема сессии."""
    for question in snapshot.user_messages:
        text = " ".join((question or "").split())
        if text:
            return text[:TOPIC_MAX_CHARS]
    return None


async def classify_snapshot(snapshot: SessionSnapshot) -> Optional[Classification]:
    """Штатный классификатор: детерминированный, без модели и I/O.

    Порядок чтения, первое совпадение побеждает:

    1. ``escalated`` — ожидался человек: ответил или taken_over (#43, не догадка).
       Абсолютный приоритет: End chat после просьбы о человеке всё равно escalated.
    2. ``resolved`` — посетитель сам завершил (#75). End chat сильнее idle-sweep.
    3. ``no-answer`` — реальный вопрос, последний ответ бота с флагом unanswered (#42).
    4. ``abandoned`` — ни одного ответа посетителю или пустой диалог.
    5. ``resolved`` — бот ответил, человек не нужен.
    """
    if snapshot.human_replied_at is not None or snapshot.mode == "human" \
            or snapshot.status == "taken_over":
        return Classification(outcome="escalated", topic=derive_topic(snapshot))

    if (snapshot.closed_by or "").strip().lower() == "visitor":
        return Classification(outcome="resolved", topic=derive_topic(snapshot))

    assistants = snapshot.assistant_messages
    if assistants:
        last_content, last_unanswered, _sender = assistants[-1]
        if last_unanswered and normalize_text(last_content):
            return Classification(outcome="no-answer", topic=derive_topic(snapshot))
    if not assistants:
        return Classification(outcome="abandoned", topic=derive_topic(snapshot))
    return Classification(outcome="resolved", topic=derive_topic(snapshot))


#: Классификатор по умолчанию для планировщика.
DEFAULT_CLASSIFIER: Classifier = classify_snapshot


def provider_configured(agent: Optional[Agent]) -> bool:
    """True, если агент реально может достучаться до модели.

    Только model-backed классификаторы. Штатный детерминированный — без провайдера;
    кастомный с ``requires_provider = True`` пропускается планировщиком с одним
    логом при False, без traceback на тик.
    """
    if agent is None:
        return False
    if not getattr(agent, "api_key", None):
        return False
    return bool(getattr(agent, "model", None))


def requires_provider(classifier: Classifier) -> bool:
    """Нужен ли классификатору живой провайдер (opt-in, по умолчанию False)."""
    return bool(getattr(classifier, "requires_provider", False))


# --- строки БД для планировщика ---


def snapshot_from_rows(
    row: ChatSession, messages: Sequence[ChatMessage]
) -> SessionSnapshot:
    """Заморозить сессию и сообщения в value object для классификатора."""
    return SessionSnapshot(
        session_db_id=row.id,
        agent_id=row.agent_id,
        status=str(row.status or ""),
        mode=str(row.mode or "ai"),
        human_replied_at=row.human_replied_at,
        message_count=int(row.message_count or 0),
        closed_by=getattr(row, "closed_by", None),
        messages=tuple(
            (
                str(message.role),
                message.content or "",
                bool(message.is_unanswered),
                message.sender_type,
            )
            for message in messages
        ),
    )


def classify_candidates_query(cutoff: datetime, limit: int):
    """Строки для тика: завершены, тихие, ещё без классификации."""
    return (
        select(ChatSession)
        .where(
            ChatSession.status.in_(CLASSIFIABLE_STATUSES),
            ChatSession.outcome.is_(None),
            or_(
                ChatSession.updated_at <= cutoff,
                (ChatSession.updated_at.is_(None))
                & (ChatSession.created_at <= cutoff),
            ),
        )
        .order_by(ChatSession.created_at.asc())
        .limit(limit)
    )
