"""Метрики аналитики для консоли оператора (#45).

Два контракта: **C4** (GET /admin/analytics) и **#45** (плитки с дельтой и подписью
окна). Плитки только через `build_tile`; `delta_pct` при previous=0 не даёт NaN/Infinity.
Числа из существующих строк без отдельных счётчиков.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

# Аналитика: прямой ORM chat — инфраструктурное исключение для спецзапросов.
from app.modules.chat.models import ChatSession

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