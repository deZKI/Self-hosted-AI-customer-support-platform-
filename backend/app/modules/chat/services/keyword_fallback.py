"""Scripted keyword fallback (#60): ответ посетителю из курируемой пары без LLM.

Третий источник ответа. `restricted_reply` — тупик; здесь только строки из
`qa_items`, трогается лишь БД.

Намеренно вне семантического пути (`QaService.search`): тот *эмбеддит запрос*,
чего нет при аварии, ради которой сделана эта фича. `match()` — чистый stdlib:
без сети, эмбеддингов и случайности; один и тот же текст по одним строкам →
одна и та же пара.

Сопоставление по спецификации:

* нормализация с обеих сторон — NFKC, lowercase, не ``[\\w]`` → пробел, схлопывание,
  strip;
* keyword матчится как целый токен (``" kw "`` в ``" msg "``)
  **или** как непрерывная подстрока длиной ≥2;
* keyword короче 2 после нормализации сюда не доходит (endpoint при записи
  отклоняет), но `match()` всё равно игнорирует — страховка от строк до валидации;
* score — по одному баллу на keyword; ничьи: ``hits`` desc, затем ``id`` asc
  (детерминированный порядок).
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge.exports import QaItem

# Всё, что не буква, цифра или underscore — разделитель.
_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)
_WHITESPACE = re.compile(r"\s+")

# Односимвольный keyword (иероглиф или «a») матчит почти всё — на запись
# отклоняем, здесь тоже не матчим.
MIN_KEYWORD_LENGTH = 2

# Единственный mode, при котором keyword-путь доступен. Устаревшие значения #44
# через reader endpoint читаются как `off`.
KEYWORD_MODES = frozenset({"keyword"})

@dataclass(frozen=True)
class KeywordHit:
    """Одна отданная пара. Frozen — вызывающий не может подменить результат."""

    qa_id: str
    question: str
    answer: str
    score: float
    matched: list[str]

def normalize(text: str) -> str:
    """NFKC → lowercase → пунктуация в пробелы → схлопывание → strip.

    NFKC первым, чтобы полноширинные формы китайской IME (`，？！`, `Ａ`)
    свелись к ASCII до прохода разделителей, и `Ｒｅｔｕｒｎ` стал `return`.
    """
    if not text:
        return ""
    folded = unicodedata.normalize("NFKC", text).lower()
    spaced = _NON_WORD.sub(" ", folded)
    return _WHITESPACE.sub(" ", spaced).strip()

def _field(item: Any, name: str, default: Any = None) -> Any:
    """Поле *name* из ORM, dataclass или dict (бенчмарк)."""
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)

def _keywords(item: Any) -> list[str]:
    """Нормализованные keywords пары, без пустых и односимвольных."""
    raw = _field(item, "keywords") or []
    if isinstance(raw, str):
        # Защита: строка до JSON-колонки или ручная правка БД.
        raw = raw.split(",")
    if not isinstance(raw, (list, tuple, set)):
        return []
    keywords: list[str] = []
    for keyword in raw:
        if not isinstance(keyword, str):
            continue
        normalised = normalize(keyword)
        if len(normalised) < MIN_KEYWORD_LENGTH:
            continue
        keywords.append(normalised)
    return keywords

def match(items: Iterable[Any], message: str) -> KeywordHit | None:
    """Лучшее совпадение для *message* или ``None``.

    *items* — всё с ``id``, ``question``, ``answer``, ``keywords``,
    ``hits``, ``enabled`` (ORM или dict для бенчмарка без БД).

    Порядок полный и детерминированный: ``score`` desc, ``hits`` desc, ``id`` asc.
    """
    normalised_message = normalize(message)
    if not normalised_message:
        return None
    # Токенный матч — с паддингом; подстрока — по обычной строке; обе из одной нормализации.
    padded_message = f" {normalised_message} "

    # Ключ сортировки (-score, -hits, id): меньше — лучше. Кортеж — одно сравнение.
    best_key: tuple[float, int, str] | None = None
    best_item: Any = None
    best_matched: list[str] = []
    best_score = 0.0

    for item in items:
        if not _field(item, "enabled", True):
            continue
        keywords = _keywords(item)
        if not keywords:
            continue

        matched: list[str] = []
        for keyword in keywords:
            # Сначала целый токен, затем подстрока ≥2 символов.
            # Односимвольные сюда не доходят: отсечены в `_keywords()`.
            if f" {keyword} " in padded_message:
                matched.append(keyword)
            elif keyword in normalised_message:
                matched.append(keyword)
        if not matched:
            continue

        # По тексту issue: «длина совпавшего / длина keyword, сумма» = 1.0 на keyword.
        # Float оставлен для отображения в UI.
        score = float(sum(len(kw) / max(len(kw), 1) for kw in matched))
        key = (-score, -int(_field(item, "hits", 0) or 0), str(_field(item, "id", "")))

        if best_key is None or key < best_key:
            best_key = key
            best_item = item
            best_matched = matched
            best_score = score

    if best_item is None:
        return None

    return KeywordHit(
        qa_id=str(_field(best_item, "id", "")),
        question=_field(best_item, "question", "") or "",
        answer=_field(best_item, "answer", "") or "",
        score=best_score,
        matched=best_matched,
    )

async def match_for_kb(
    db: AsyncSession, kb_id: str, message: str
) -> KeywordHit | None:
    """Один SELECT по enabled-парам KB, затем `match()`.

    Без эмбеддинга, Qdrant и провайдера — смысл фичи.
    Неизвестный ``kb_id`` → нет строк → ``None``.
    """
    if not kb_id:
        return None
    rows = (
        await db.scalars(
            select(QaItem).where(
                QaItem.kb_id == kb_id,
                QaItem.enabled.is_(True),
            )
        )
    ).all()
    if not rows:
        return None
    return match(rows, message)

async def keyword_mode_enabled(agent: Any) -> bool:
    """True, если ``fallback_mode`` агента включает keyword-путь.

    Неизвестное/отсутствующее значение → ``off``: апгрейд без колонки ничего
    не меняет.
    """
    if agent is None:
        return False
    mode = _field(agent, "fallback_mode", None)
    if not isinstance(mode, str):
        return False
    return mode.strip().lower() in KEYWORD_MODES