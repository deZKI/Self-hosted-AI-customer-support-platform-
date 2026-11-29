"""Выборочная антиспам-проверка (#44).

До этого файла отдельной проверки не было — модуль *есть* проверка: эвристика
на stdlib и правило сэмплинга *когда* её вызывать.

Зачем сэмплинг: каждое сообщение — полный проход (у hosted moderation ещё и сеть);
большинство ходов явно нормальные. Chatbase проверяет 2, 4, 8, 16 — экспонента
на сессию: бот ловится рано, сессия на 16 ходов платит максимум за 4 проверки.

Попадание ставит `paused` (контракт C3) вместо ответа: `should_ai_answer` уже
отказывает `paused` — сообщение сохраняется, бот молчит. Пауза на сессию;
*новая* сессия того же посетителя снова `active`.
"""

from __future__ import annotations

import logging
import re
from typing import List, Optional

logger = logging.getLogger(__name__)

# Контракт C3: `paused` — контроль затрат, не то же, что `closed`.
PAUSED_STATUS = "paused"

# Индексы *отвеченных* ходов для проверки. Экспонента с потолком — после cap
# длинная сессия больше не проверяется (200 ходов — не бот).
SPAM_CHECK_BASE = 2
SPAM_CHECK_MAX_TURN = 64

_URL_RE = re.compile(r"https?://", re.IGNORECASE)
# Телефоноподобная последовательность: 11+ цифр подряд (CN mobile — 11).
_PHONE_RUN_RE = re.compile(r"\d{11,}")
# Один символ 12+ раз подряд.
_REPEAT_RUN_RE = re.compile(r"(.)\1{11,}", re.DOTALL)

# Промо/скам лексика. Латиница и китайский, сравнение после lower.
_PROMO_TERMS = (
    "代刷",
    "刷单",
    "兼职日结",
    "博彩",
    "赌场",
    "开户入金",
    "免费领取",
    "点击链接",
    "加微信",
    "加微",
    "联系客服领取",
    "稳赚",
    "内幕消息",
    "加密货币投资",
    "usdt",
    "casino",
    "viagra",
    "cialis",
    "porn",
    "xxx",
    "free money",
    "click here",
    "earn per day",
    "work from home",
)

# Короче — недостаточно сигнала для суждения.
_MIN_LENGTH = 8

def spam_check_indices(max_turn: int = SPAM_CHECK_MAX_TURN) -> List[int]:
    """Индексы отвеченных ходов для проверки до `max_turn` включительно.

    `spam_check_indices(16) == [2, 4, 8, 16]` — лестница из issue.
    """
    if max_turn < SPAM_CHECK_BASE:
        return []
    indices: List[int] = []
    turn = SPAM_CHECK_BASE
    while turn <= min(max_turn, SPAM_CHECK_MAX_TURN):
        indices.append(turn)
        turn *= 2
    return indices

def is_sampled_turn(turn_number: int) -> bool:
    """True, если `turn_number`-й отвеченный ход попадает под проверку.

    `turn_number` с 1: первый отвеченный ход сессии — 1, не проверяется
    (первое сообщение посетителя всегда получает ответ).
    """
    if turn_number < SPAM_CHECK_BASE or turn_number > SPAM_CHECK_MAX_TURN:
        return False
    return turn_number in spam_check_indices(SPAM_CHECK_MAX_TURN)

def next_answered_turn(session) -> int:
    """1-based индекс хода, который вот-вот будет отвечен.

    `ai_turn_count` — уже отвеченные; готовится +1. Старые строки без колонки → 0.
    """
    answered = getattr(session, "ai_turn_count", None) or 0
    return int(answered) + 1

def classify_message(text: str) -> Optional[str]:
    """Причина, по которой `text` похож на abuse, или ``None`` если норма.

    Консервативно и без зависимостей. Ложное срабатывание паузит реального
    посетителя — хуже пропущенного спама; каждое правило — сильное evidence.
    """
    body = (text or "").strip()
    if len(body) < _MIN_LENGTH:
        return None

    if len(_URL_RE.findall(body)) >= 4:
        return "url_flood"

    if _REPEAT_RUN_RE.search(body):
        return "repeated_chars"

    collapsed = re.sub(r"\s+", "", body)
    if len(collapsed) >= 40 and len(set(collapsed)) <= 6:
        return "low_diversity"

    lowered = collapsed.lower()
    hits = sorted({term for term in _PROMO_TERMS if term in lowered})
    if not hits:
        return None
    if len(hits) >= 2:
        return "promo"
    if _URL_RE.search(body):
        return "promo_link"
    if _PHONE_RUN_RE.search(collapsed):
        return "promo_contact"
    return None

def is_spam(text: str) -> bool:
    """True, если сессию нужно поставить на паузу."""
    return classify_message(text) is not None

async def screen_answered_turn(
    session,
    message: str,
    db,
) -> Optional[str]:
    """Проверить `message` на sampled-ходе и при hit поставить сессию на паузу.

    Returns:
        Причина (`"url_flood"`, …) при паузе, иначе ``None``. Вызывающий
        (prepare) делает commit — пауза переживает сбой дальше по запросу.
        Здесь только мутация + flush, без commit/rollback.
    """
    # Сессии, где бот всё равно не отвечает (paused, taken over, …) не проверяем:
    # `ai_turn_count` заморожен — иначе один и тот же rung лестницы на каждом сообщении.
    if not session.should_ai_answer():
        return None

    turn = next_answered_turn(session)
    if not is_sampled_turn(turn):
        return None

    reason = classify_message(message)
    if reason is None:
        return None

    logger.warning(
        "Антиспам приостановил сессию %s на отвеченном ходе %s (%s)",
        getattr(session, "session_id", None),
        turn,
        reason,
        extra={"event": "chat.spam.paused", "session_id": getattr(session, "session_id", None)},
    )
    from app.modules.chat.repositories import ChatSessionRepository

    session.status = PAUSED_STATUS
    # Flush без commit: prepare фиксирует паузу в своей транзакции.
    await ChatSessionRepository(db).flush_session(session)
    return reason