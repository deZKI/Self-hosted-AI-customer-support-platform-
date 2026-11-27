"""Бизнес-часы (#43, контракт C6) — `zoneinfo`, не фиксированный offset.

`agent.business_hours` — JSON::

    {"timezone": "Asia/Shanghai",
     "schedule": [{"day": 0, "start": 540, "end": 1080}]}

* ``day`` — 0 = понедельник (``weekday()``), ``start``/``end`` — минуты от локальной полуночи.
* ``end <= start`` — диапазон через полночь (22:00→02:00 — один диапазон в день открытия).
* Разрешение через `zoneinfo.ZoneInfo`: DST на стороне библиотеки, расписание — wall-clock.
* Нет конфига / пустой schedule / мусор = всегда онлайн, с warning при неразборчивом.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

MINUTES_PER_DAY = 24 * 60
_WEEK = 7

# Доп. дни вокруг «сегодня»: диапазон, открытый вчера и завтра, оба учитываются.
_DAY_WINDOW = (-1, 0, 1, 2)


def _as_utc(now: Optional[datetime]) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        # Naive datetime в кодовой базе — UTC (SQLite теряет offset, пишут UTC).
        return now.replace(tzinfo=timezone.utc)
    return now


def _parse_config(agent) -> Optional[tuple[ZoneInfo, list[tuple[int, int, int]]]]:
    """``(tz, [(day, start, end), ...])`` или None, если часы не настроены.

    Мусор логируется и трактуется как «нет часов» = всегда онлайн: сломанное
    расписание не должно отрезать чат.
    """
    raw = getattr(agent, "business_hours", None) if agent is not None else None
    if not raw:
        return None
    if not isinstance(raw, dict):
        logger.warning(
            "business_hours не является объектом (%s); агент считается всегда онлайн",
            type(raw).__name__,
        )
        return None

    tz_name = raw.get("timezone")
    if not isinstance(tz_name, str) or not tz_name.strip():
        logger.warning("business_hours без timezone; агент считается всегда онлайн")
        return None
    try:
        tz = ZoneInfo(tz_name.strip())
    except Exception:
        # ZoneInfoNotFoundError / ValueError / OSError: неизвестное IANA-имя.
        logger.warning(
            "timezone business_hours %r не является известным IANA-именем; "
            "агент считается всегда онлайн",
            tz_name,
        )
        return None

    schedule = raw.get("schedule")
    if schedule is None:
        return None
    if not isinstance(schedule, list):
        logger.warning(
            "business_hours.schedule не является списком (%s); агент считается всегда онлайн",
            type(schedule).__name__,
        )
        return None

    ranges: list[tuple[int, int, int]] = []
    for entry in schedule:
        if not isinstance(entry, dict):
            logger.warning("запись schedule business_hours не является объектом: %r", entry)
            return None
        try:
            day = int(entry["day"])
            start = int(entry["start"])
            end = int(entry["end"])
        except (KeyError, TypeError, ValueError):
            logger.warning("запись schedule business_hours неразборчива: %r", entry)
            return None
        if not (0 <= day < _WEEK) or not (0 <= start <= MINUTES_PER_DAY) or not (
            0 <= end <= MINUTES_PER_DAY
        ):
            logger.warning(
                "запись schedule business_hours вне допустимого диапазона: %r", entry
            )
            return None
        ranges.append((day, start, end))

    if not ranges:
        # Часовой пояс без диапазонов не задаёт, когда открыто.
        return None
    return tz, ranges


def _is_open_at(ranges: list[tuple[int, int, int]], weekday: int, minutes: int) -> bool:
    """Попадает ли ``minutes`` после полуночи в ``weekday`` в любой диапазон?"""
    for day, start, end in ranges:
        if start < end:
            if weekday == day and start <= minutes < end:
                return True
        else:
            # Через полночь: открытие в `day`, закрытие на следующем дне недели.
            if weekday == day and minutes >= start:
                return True
            if weekday == (day + 1) % _WEEK and minutes < end:
                return True
    return False


def _localize(day: date, minutes: int, tz: ZoneInfo) -> datetime:
    """Момент границы по местному времени, с учётом DST.

    Локальное время может быть неоднозначным (откат: 01:30 дважды) или
    отсутствующим (перевод: 01:30 не бывает). `zoneinfo` с обоими ``fold`` и
    earliest instant: откат — первое вхождение, перевод — окно перехода, не ±час.
    Нигде арифметика с фиксированным offset — только ответ библиотеки на дату.
    """
    naive = datetime.combine(day, time(0, 0)) + timedelta(minutes=minutes)
    first = naive.replace(tzinfo=tz, fold=0)
    second = naive.replace(tzinfo=tz, fold=1)
    earliest = min(
        first.astimezone(timezone.utc), second.astimezone(timezone.utc)
    )
    return earliest.astimezone(tz)


def is_online(agent, now: Optional[datetime] = None) -> bool:
    """True, если агент в настроенных часах (нет конфига — всегда онлайн)."""
    parsed = _parse_config(agent)
    if parsed is None:
        return True
    tz, ranges = parsed
    local = _as_utc(now).astimezone(tz)
    minutes = local.hour * 60 + local.minute
    return _is_open_at(ranges, local.weekday(), minutes)


def next_transition(agent, now: Optional[datetime] = None) -> Optional[datetime]:
    """Следующий момент смены `is_online` или None без настроенных часов.

    В часовом поясе агента — ``.hour`` это стена, которую настроил оператор
    (смысл DST-ассертов в тестах).
    """
    parsed = _parse_config(agent)
    if parsed is None:
        return None
    tz, ranges = parsed

    moment = _as_utc(now)
    local_today = moment.astimezone(tz).date()

    candidates: list[datetime] = []
    for offset in _DAY_WINDOW:
        day = local_today + timedelta(days=offset)
        for _day_index, start, end in ranges:
            candidates.append(_localize(day, start, tz))
            candidates.append(_localize(day, end, tz))

    future = [candidate for candidate in candidates if candidate > moment]
    if not future:
        return None
    return min(future)


def config_payload(agent) -> Optional[dict[str, Any]]:
    """Публичное значение `business_hours` для `config:public` (raw или None)."""
    raw = getattr(agent, "business_hours", None) if agent is not None else None
    return raw if isinstance(raw, dict) else None


def away_message(agent) -> Optional[str]:
    """Текст «мы offline» оператора или None — вызывающий подставит свой default."""
    message = getattr(agent, "away_message", None) if agent is not None else None
    if isinstance(message, str) and message.strip():
        return message
    return None
