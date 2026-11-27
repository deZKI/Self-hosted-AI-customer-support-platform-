"""Гейт ответа сессии (#43, контракт C3) — единый источник истины.

Две независимые оси решают, кто отвечает следующим:

* ``status`` — жизненный цикл: ``active | taken_over | resolved | closed | paused``.
  ``resolved`` (оператор закрыл вопрос) — **не** ``closed`` (таймаут неактивности /
  контроль затрат), чтобы список сессий их различал.
* ``mode`` — кто должен отвечать: ``ai | human``. Один ответ оператора ставит
  ``mode="human"`` без смены ``status``, то есть «человек ответил, бот ещё
  доступен»; ``taken_over`` подразумевает ``mode="human"``.

Бот отвечает только при ``active`` **и** ``ai``. Во всех остальных случаях
сообщение посетителя сохраняется, ответа нет. И ``/chat``, и ``/chat/stream``
проходят через `answer_gate` (это `should_ai_answer` плюс ось бизнес-часов,
#43 контракт C6), чтобы правило не расходилось между поверхностями.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from app.modules.chat.services.business_hours import is_online

logger = logging.getLogger(__name__)

AI_MODE = "ai"
HUMAN_MODE = "human"

# Токен причины «с сессией всё в порядке, расписание закрыто».
AFTER_HOURS = "after_hours"

# Терминальные для бота статусы: сообщение посетителя всё равно сохраняется,
# assistant-turn не создаётся.
NO_ANSWER_STATUSES = frozenset({"taken_over", "resolved", "closed", "paused"})

# `ChatSession.mode` nullable у строк, записанных до появления колонки.
DEFAULT_MODE = AI_MODE


def session_mode(session) -> str:
    """Эффективный mode строки сессии (legacy NULL читается как ``ai``)."""
    mode = getattr(session, "mode", None)
    if mode in (AI_MODE, HUMAN_MODE):
        return mode
    return DEFAULT_MODE


def should_ai_answer(session) -> bool:
    """True только при status == 'active' и mode == 'ai'."""
    if session is None:
        return False
    if getattr(session, "status", None) != "active":
        return False
    return session_mode(session) == AI_MODE


def no_answer_reason(session) -> Optional[str]:
    """Почему бот молчит — стабильный машинный токен (``None``, если отвечает).

    ``human`` — «ожидается человек, но никто не забрал сессию» (эскалация
    на стороне посетителя). Виджет мапит токен на свою локализацию; бэкенд
    не отдаёт пользовательский текст для этого.
    """
    if session is None:
        return "missing"
    status = getattr(session, "status", None)
    if status in NO_ANSWER_STATUSES:
        return status
    if session_mode(session) == HUMAN_MODE:
        return "human"
    return None


def answer_gate(session, agent=None, now: Optional[datetime] = None) -> Optional[str]:
    """Единый гейт ответа: ``None`` — бот отвечает, иначе причина молчания.

    Сначала `should_ai_answer` (status/mode), чтобы сессия, которую оператор
    уже забрал, никогда не отдавала ``after_hours`` — человек на линии, часы
    не важны. Только ``active``/``ai`` затем смотрит бизнес-часы агента; без
  (или с неразборчивым) конфигом `is_online` всегда онлайн.

    ``now`` — чтобы тесты фиксировали момент, а не гонялись с wall clock.
    """
    if not should_ai_answer(session):
        return no_answer_reason(session) or getattr(session, "status", None) or "missing"
    if not is_online(agent, now):
        return AFTER_HOURS
    return None

def set_mode(session, mode: str) -> None:
    """Назначить проверенный mode; иное — ошибка программирования."""
    if mode not in (AI_MODE, HUMAN_MODE):
        raise ValueError(f"invalid session mode: {mode!r}")
    session.mode = mode


def mark_human_replied(session, now: Optional[datetime] = None) -> bool:
    """Проставить ``human_replied_at`` только при *первом* сообщении человека.

    Returns:
        True, если метка выставлена этим вызовом (для одноразового лога/рассылки).
    """
    if getattr(session, "human_replied_at", None) is not None:
        return False
    session.human_replied_at = now or datetime.now(timezone.utc)
    return True