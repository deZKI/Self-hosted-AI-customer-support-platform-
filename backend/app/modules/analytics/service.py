"""Метрики аналитики для консоли оператора (#45).

Два контракта: **C4** (GET /admin/analytics) и **#45** (плитки с дельтой и подписью
окна). Плитки только через `build_tile`; `delta_pct` при previous=0 не даёт NaN/Infinity.
Числа из существующих строк без отдельных счётчиков.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional, Sequence

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatMessage, ChatSession
from app.modules.leads.models import Lead

logger = logging.getLogger(__name__)

#: Диапазоны консоли: целое число дней; предыдущее окно той же длины.
DEFAULT_RANGE = "7d"
RANGE_DAYS: dict[str, int] = {"24h": 1, "7d": 7, "30d": 30, "90d": 90}

#: Подпись окна сравнения по локали ответа; с данными, не в gettext —
#: payload плитки читают SPA и скрипты, окно должно ехать с числом.
WINDOW_LABELS: dict[str, str] = {
    "ru-RU": "за пред. {days} дн.",
    "en-US": "vs previous {days} days",
}

#: Колонки CSV по порядку (заморожены в issue).
CSV_COLUMNS: tuple[str, ...] = (
    "date",
    "sessions",
    "messages",
    "answered",
    "unanswered",
    "leads",
    "negative_feedback",
    "avg_confidence",
)

#: Исходы async-классификатора (#45) и split консоли; порядок — порядок чтения.
OUTCOMES: tuple[str, ...] = ("resolved", "abandoned", "escalated", "no-answer")

#: Префикс ячейки — формула в Excel/Sheets (оператор открывает на Windows).
FORMULA_PREFIXES = ("=", "+", "-", "@")

UTF8_BOM = "\ufeff"


# ------------------------------------------------------------------ windows


@dataclass(frozen=True)
class Window:
    """Одно окно анализа и равное по длине окно перед ним."""

    days: float
    start: datetime
    end: datetime
    previous_start: datetime
    previous_end: datetime

    def as_dict(self) -> dict[str, Any]:
        return {
            "from": self.start.isoformat(),
            "to": self.end.isoformat(),
            "previous_from": self.previous_start.isoformat(),
            "previous_to": self.previous_end.isoformat(),
        }


def _utc_midnight(value: datetime) -> datetime:
    """Обрезка до 00:00 UTC — граница, по которой бакетится дневной CSV."""
    return value.astimezone(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )


def resolve_window(
    range_key: Optional[str] = None, *, now: Optional[datetime] = None
) -> Window:
    """Преобразует токен диапазона в текущее и предыдущее окна.

    Окна выровнены по полуночи UTC: окно из ``N`` дней — ровно ``N`` календарных
    дней («сегодня плюс N−1 дней до него»). Тогда число строк CSV равно длине окна
    в днях (граница в середине дня дала бы ``N+1`` дат и размер экспорта зависел бы
    от часа клика), а предыдущее окно остаётся той же длины.

    Raises:
        ``ValueError`` для неизвестного токена — вызывающий код отдаёт 400,
        а не молча анализирует чужое окно.
    """
    key = (range_key or DEFAULT_RANGE).strip()
    if key not in RANGE_DAYS:
        raise ValueError(f"unknown range: {range_key!r}")
    days = RANGE_DAYS[key]
    today = _utc_midnight(now or datetime.now(timezone.utc))
    start = today - timedelta(days=days - 1)
    end = today + timedelta(days=1)
    return Window(
        days=days,
        start=start,
        end=end,
        previous_start=start - timedelta(days=days),
        previous_end=start,
    )


def window_from_bounds(start: datetime, end: datetime) -> Window:
    """Явные ``from``/``to`` (контракт C4) → окно и предыдущее той же длины."""
    span = end - start
    if span.total_seconds() <= 0:
        raise ValueError("`from` must be before `to`")
    return Window(
        days=span.total_seconds() / 86400,
        start=start,
        end=end,
        previous_start=start - span,
        previous_end=start,
    )


def locale_key(locale: Optional[str]) -> str:
    """Сопоставляет локаль запроса с одним из двух встроенных каталогов."""
    if locale and str(locale).lower().startswith("en"):
        return "en-US"
    # По умолчанию русский, в т.ч. legacy zh-* Accept-Language и пустая локаль.
    return "ru-RU"


def _pretty_days(days: Any) -> Any:
    """Целые дни — целым числом; дробный интервал — с одним знаком после запятой."""
    try:
        value = float(days)
    except (TypeError, ValueError):
        return days
    return int(value) if value == int(value) else round(value, 1)


def window_label(days: Any, locale: Optional[str] = None) -> str:
    """Окно словами: «за пред. 7 дн.» / «vs previous 7 days»."""
    template = WINDOW_LABELS[locale_key(locale)]
    if abs(float(days) - 1) < 1e-9:
        # «1 day», не «1 days»: подпись — проза для оператора.
        template = template.replace("{days} days", "{days} day")
    return template.format(days=_pretty_days(days))


# -------------------------------------------------------------------- tiles


def _number(value: Any) -> Any:
    """None → 0; целые остаются целыми; float сохраняет значение."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    return int(number) if number == int(number) else number


def _round(value: float) -> Any:
    rounded = round(float(value), 4)
    return int(rounded) if rounded == int(rounded) else rounded


def build_tile(current: Any, previous: Any, label: str) -> dict[str, Any]:
    """Единственный сборщик плитки: ``(current, previous, window_label)`` → плитка.

    Все плитки консоли и метрики словаря C4 проходят через эту функцию: подпись
    окна не теряется, а при previous=0 не получается ``NaN`` или ``+Infinity%``.
    """
    current_value = _number(current)
    previous_value = _number(previous)

    if previous_value == 0:
        # Нет базы: процент — деление на ноль. Различаем «дважды ничего» и «появилось новое».
        return {
            "value": current_value,
            "previous": previous_value,
            "delta": _round(current_value - previous_value),
            "delta_pct": None,
            "delta_kind": "none" if current_value == 0 else "new",
            "window_label": label,
        }

    delta_pct = (current_value - previous_value) / previous_value * 100
    return {
        "value": current_value,
        "previous": previous_value,
        "delta": _round(current_value - previous_value),
        "delta_pct": round(delta_pct, 1),
        "delta_kind": "pct",
        "window_label": label,
    }


def frozen_metric(tile: dict[str, Any]) -> dict[str, Any]:
    """Проецирует плитку на четыре ключа, зафиксированные контрактом C4."""
    return {
        "value": tile["value"],
        "previous": tile["previous"],
        "delta": tile["delta"],
        "delta_pct": tile["delta_pct"],
    }


# ----------------------------------------------------------------- queries


def human_handoff_predicate():
    """SQL-предикат: «в сессии ожидался человек» (две оси #43)."""
    return (
        (ChatSession.human_replied_at.isnot(None))
        | (ChatSession.status == "taken_over")
        | (ChatSession.mode == "human")
    )


async def collect_metrics(
    db: AsyncSession,
    agent_ids: Sequence[str],
    start: datetime,
    end: datetime,
) -> dict[str, Any]:
    """Все числа консоли за одно окно — только из существующих строк."""
    ids = list(agent_ids) or ["__none__"]
    session_scope = (
        ChatSession.agent_id.in_(ids),
        ChatSession.created_at >= start,
        ChatSession.created_at < end,
    )
    message_scope = (
        ChatMessage.created_at >= start,
        ChatMessage.created_at < end,
    )
    assistant = ChatMessage.role == "assistant"

    async def _session_count(*extra) -> int:
        return int(
            await db.scalar(
                select(func.count(ChatSession.id)).where(*session_scope, *extra)
            )
            or 0
        )

    async def _message_count(*extra) -> int:
        value = await db.scalar(
            select(func.count(ChatMessage.id))
            .select_from(ChatMessage)
            .join(ChatSession, ChatSession.id == ChatMessage.session_id)
            .where(ChatSession.agent_id.in_(ids), *message_scope, *extra)
        )
        return int(value or 0)

    sessions = await _session_count()
    visitors = int(
        await db.scalar(
            select(func.count(func.distinct(ChatSession.visitor_id))).where(
                *session_scope,
                ChatSession.visitor_id.isnot(None),
                ChatSession.visitor_id != "",
            )
        )
        or 0
    )
    handoffs = await _session_count(human_handoff_predicate())
    conversations = int(
        await db.scalar(
            select(func.count(func.distinct(ChatSession.id)))
            .select_from(ChatSession)
            .join(ChatMessage, ChatMessage.session_id == ChatSession.id)
            .where(*session_scope, ChatMessage.role == "user")
        )
        or 0
    )
    ai_replies = await _message_count(
        assistant, func.coalesce(ChatMessage.sender_type, "") != "human"
    )
    answered = await _message_count(assistant, ChatMessage.is_unanswered.is_(False))
    unanswered = await _message_count(assistant, ChatMessage.is_unanswered.is_(True))
    negative_feedback = await _message_count(ChatMessage.rating == -1)
    positive_feedback = await _message_count(ChatMessage.rating == 1)
    rated = await _message_count(ChatMessage.rating.in_((1, -1)))
    avg_confidence = await db.scalar(
        select(func.avg(ChatMessage.confidence))
        .select_from(ChatMessage)
        .join(ChatSession, ChatSession.id == ChatMessage.session_id)
        .where(
            ChatSession.agent_id.in_(ids),
            *message_scope,
            assistant,
            ChatMessage.confidence.isnot(None),
        )
    )
    leads = int(
        await db.scalar(
            select(func.count(Lead.id)).where(
                Lead.agent_id.in_(ids), Lead.created_at >= start, Lead.created_at < end
            )
        )
        or 0
    )

    return {
        "sessions": sessions,
        # В схеме нет строки «виджет открыт», счётчик, который должен синхронизировать
        # job, запрещён — первый шаг воронки = сессия, которую открытие реально дало.
        # Открытие без сообщения не оставляет следа и не считается.
        "widget_opens": sessions,
        "conversations": conversations,
        "visitors": visitors,
        "messages": await _message_count(),
        "ai_replies": ai_replies,
        "answered": answered,
        "unanswered": unanswered,
        "handoffs": handoffs,
        "leads": leads,
        "negative_feedback": negative_feedback,
        "positive_feedback_rate": (
            round(int(positive_feedback) / int(rated), 4) if rated else 0.0
        ),
        "avg_confidence": (
            round(float(avg_confidence), 4) if avg_confidence is not None else None
        ),
    }


async def daily_series(
    db: AsyncSession,
    agent_ids: Sequence[str],
    start: datetime,
    end: datetime,
) -> list[dict[str, Any]]:
    """Одна строка CSV на каждый день окна.

    Намеренно с нулями: число строк = длина окна (экспорт сверяется с плиткой),
    тихий день виден, а не пропадает из выгрузки.
    """
    ids = list(agent_ids) or ["__none__"]
    day = func.date

    sessions_by_day = {
        str(row[0]): int(row[1] or 0)
        for row in (
            await db.execute(
                select(day(ChatSession.created_at), func.count(ChatSession.id))
                .where(
                    ChatSession.agent_id.in_(ids),
                    ChatSession.created_at >= start,
                    ChatSession.created_at < end,
                )
                .group_by(day(ChatSession.created_at))
            )
        ).all()
    }
    leads_by_day = {
        str(row[0]): int(row[1] or 0)
        for row in (
            await db.execute(
                select(day(Lead.created_at), func.count(Lead.id))
                .where(
                    Lead.agent_id.in_(ids),
                    Lead.created_at >= start,
                    Lead.created_at < end,
                )
                .group_by(day(Lead.created_at))
            )
        ).all()
    }

    messages_by_day: dict[str, int] = {}
    answered_by_day: dict[str, int] = {}
    unanswered_by_day: dict[str, int] = {}
    negative_by_day: dict[str, int] = {}
    confidence_by_day: dict[str, Optional[float]] = {}
    for row in (
        await db.execute(
            select(
                day(ChatMessage.created_at),
                func.count(ChatMessage.id),
                func.sum(cast(ChatMessage.is_unanswered.is_(True), Integer)),
                func.sum(cast(ChatMessage.rating == -1, Integer)),
                func.avg(ChatMessage.confidence),
            )
            .select_from(ChatMessage)
            .join(ChatSession, ChatSession.id == ChatMessage.session_id)
            .where(
                ChatSession.agent_id.in_(ids),
                ChatMessage.created_at >= start,
                ChatMessage.created_at < end,
            )
            .group_by(day(ChatMessage.created_at))
        )
    ).all():
        key = str(row[0])
        messages_by_day[key] = int(row[1] or 0)
        unanswered_by_day[key] = int(row[2] or 0)
        negative_by_day[key] = int(row[3] or 0)
        confidence_by_day[key] = (
            round(float(row[4]), 4) if row[4] is not None else None
        )
    # `answered` — отдельный grouped-запрос, не `messages - unanswered`: в `messages`
    # входят и ходы посетителя; раздельные колонки не расходятся из-за Python-арифметики.
    for row in (
        await db.execute(
            select(day(ChatMessage.created_at), func.count(ChatMessage.id))
            .select_from(ChatMessage)
            .join(ChatSession, ChatSession.id == ChatMessage.session_id)
            .where(
                ChatSession.agent_id.in_(ids),
                ChatMessage.created_at >= start,
                ChatMessage.created_at < end,
                ChatMessage.role == "assistant",
                ChatMessage.is_unanswered.is_(False),
            )
            .group_by(day(ChatMessage.created_at))
        )
    ).all():
        answered_by_day[str(row[0])] = int(row[1] or 0)

    rows: list[dict[str, Any]] = []
    cursor = start.date()
    last = (end - timedelta(microseconds=1)).date()
    while cursor <= last:
        key = cursor.isoformat()
        rows.append(
            {
                "date": key,
                "sessions": sessions_by_day.get(key, 0),
                "messages": messages_by_day.get(key, 0),
                "answered": answered_by_day.get(key, 0),
                "unanswered": unanswered_by_day.get(key, 0),
                "leads": leads_by_day.get(key, 0),
                "negative_feedback": negative_by_day.get(key, 0),
                "avg_confidence": confidence_by_day.get(key),
            }
        )
        cursor += timedelta(days=1)
    return rows


async def outcome_split(
    db: AsyncSession,
    agent_ids: Sequence[str],
    start: datetime,
    end: datetime,
) -> dict[str, Any]:
    """Вердикт классификатора в четырёх корзинах плюс то, что ещё не разобрано.

    Классифицируются только сессии ``closed``/``resolved``; ``total`` — число
    *завершённых* сессий в окне, ``unclassified`` — сколько scheduler ещё не дошёл.
    Свежее окружение — все нули.
    """
    ids = list(agent_ids) or ["__none__"]
    finished = int(
        await db.scalar(
            select(func.count(ChatSession.id)).where(
                ChatSession.agent_id.in_(ids),
                ChatSession.created_at >= start,
                ChatSession.created_at < end,
                ChatSession.status.in_(("closed", "resolved")),
            )
        )
        or 0
    )
    counts = {outcome: 0 for outcome in OUTCOMES}
    for outcome, count in (
        await db.execute(
            select(ChatSession.outcome, func.count(ChatSession.id))
            .where(
                ChatSession.agent_id.in_(ids),
                ChatSession.created_at >= start,
                ChatSession.created_at < end,
                ChatSession.outcome.isnot(None),
            )
            .group_by(ChatSession.outcome)
        )
    ).all():
        if outcome in counts:
            counts[outcome] = int(count or 0)
    classified = sum(counts.values())
    return {
        **counts,
        "total": finished,
        "classified": classified,
        "unclassified": max(finished - classified, 0),
    }


async def top_unanswered(
    db: AsyncSession,
    agent_ids: Sequence[str],
    start: datetime,
    end: datetime,
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Самые частые вопросы без ответа — указатель в очередь #42.

    Строка несёт координаты очереди и текст вопроса; консоль ведёт на
    ``/agents/<id>/sessions?unanswered=1``. Без дублирования: ключ группировки —
    тот же normaliser, что у очереди, чтобы поверхности не расходились.
    """
    from sqlalchemy.orm import aliased

    from app.modules.knowledge.qa_router import normalized_question_sql

    ids = list(agent_ids) or ["__none__"]
    assistant = aliased(ChatMessage)
    prior_question = (
        select(ChatMessage.content)
        .where(
            ChatMessage.session_id == assistant.session_id,
            ChatMessage.role == "user",
            ChatMessage.id < assistant.id,
        )
        .order_by(ChatMessage.id.desc())
        .limit(1)
        .correlate(assistant)
        .scalar_subquery()
    )
    # Предыдущее сообщение посетителя считаем до GROUP BY: PostgreSQL не принимает
    # коррелированный подзапрос в GROUP BY с не сгруппированной внешней колонкой.
    # SQLite такой запрос принимал. CTE сохраняет тот же ключ и те же счётчики.
    rows = (
        select(
            assistant.id.label("message_id"),
            assistant.created_at.label("created_at"),
            prior_question.label("prior_question"),
        )
        .select_from(assistant)
        .join(ChatSession, ChatSession.id == assistant.session_id)
        .where(
            ChatSession.agent_id.in_(ids),
            assistant.role == "assistant",
            assistant.is_unanswered.is_(True),
            assistant.created_at >= start,
            assistant.created_at < end,
        )
        .cte("unanswered_questions")
    )
    key = func.coalesce(
        normalized_question_sql(func.trim(rows.c.prior_question)), ""
    )
    grouped = (
        select(
            key.label("question_key"),
            func.count(rows.c.message_id).label("occurrences"),
            func.max(rows.c.message_id).label("message_id"),
            func.max(rows.c.created_at).label("last_seen"),
            func.max(rows.c.prior_question).label("sample_question"),
        )
        .group_by(key)
        .order_by(func.count(rows.c.message_id).desc(), func.max(rows.c.message_id).desc())
        .limit(limit)
    )
    return [
        {
            "question": (row.sample_question or row.question_key).strip(),
            "occurrences": int(row.occurrences or 1),
            "message_id": int(row.message_id),
            "last_seen": (
                row.last_seen.isoformat() if row.last_seen is not None else None
            ),
        }
        for row in (await db.execute(grouped)).all()
        if row.question_key
    ]


def funnel_summary(metrics: dict[str, Any]) -> dict[str, Any]:
    """Открыл виджет → начал диалог → оставил лид, с конверсиями."""
    opens = int(metrics.get("widget_opens") or 0)
    conversations = int(metrics.get("conversations") or 0)
    leads = int(metrics.get("leads") or 0)
    return {
        "opens": opens,
        "conversations": conversations,
        "leads": leads,
        "conversation_rate": round(conversations / opens, 4) if opens else 0.0,
        "lead_rate": round(leads / conversations, 4) if conversations else 0.0,
    }


# --------------------------------------------------------------------- CSV


def csv_cell(value: Any) -> str:
    """Одна ячейка CSV: текст с префиксом формулы экранируется ведущим апострофом."""
    text = "" if value is None else str(value)
    if text.startswith("'"):
        # Уже экранировано продюсером — апострофы не наслаиваем.
        return text
    if text[:1] in FORMULA_PREFIXES:
        return f"'{text}"
    return text


def build_csv(rows: Iterable[dict[str, Any]]) -> str:
    """Рендер замороженного набора колонок в CRLF CSV с UTF-8 BOM.

    BOM нужен, чтобы Excel в Windows открыл ячейку с кириллицей без кракозябр;
    он должен быть самым первым символом тела.
    """
    lines = [",".join(CSV_COLUMNS)]
    for row in rows:
        lines.append(",".join(csv_cell(row.get(column)) for column in CSV_COLUMNS))
    return UTF8_BOM + "\r\n".join(lines) + "\r\n"