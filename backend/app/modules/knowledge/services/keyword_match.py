"""Keyword-matching по курируемым Q&A (#60) — без эмбеддингов и LLM.

`match()` — чистый stdlib. `match_for_kb` читает enabled-пары через QaRepository.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge.repositories.qa_repository import QaRepository

_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)
_WHITESPACE = re.compile(r"\s+")

MIN_KEYWORD_LENGTH = 2


@dataclass(frozen=True)
class KeywordHit:
    """Одна отданная пара. Frozen — вызывающий не может подменить результат."""

    qa_id: str
    question: str
    answer: str
    score: float
    matched: list[str]


def normalize(text: str) -> str:
    """NFKC → lowercase → пунктуация в пробелы → схлопывание → strip."""
    if not text:
        return ""
    folded = unicodedata.normalize("NFKC", text).lower()
    spaced = _NON_WORD.sub(" ", folded)
    return _WHITESPACE.sub(" ", spaced).strip()


def _field(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _keywords(item: Any) -> list[str]:
    raw = _field(item, "keywords") or []
    if isinstance(raw, str):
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
    """Лучшее совпадение для *message* или ``None``."""
    normalised_message = normalize(message)
    if not normalised_message:
        return None
    padded = f" {normalised_message} "

    best_item = None
    best_score = -1.0
    best_hits = -1
    best_id = ""
    best_matched: list[str] = []

    for item in items:
        if _field(item, "enabled", True) is False:
            continue
        keywords = _keywords(item)
        if not keywords:
            continue
        matched = []
        for keyword in keywords:
            as_token = f" {keyword} " in padded
            as_substring = len(keyword) >= MIN_KEYWORD_LENGTH and keyword in normalised_message
            if as_token or as_substring:
                matched.append(keyword)
        if not matched:
            continue
        score = float(len(matched))
        hits = int(_field(item, "hits", 0) or 0)
        item_id = str(_field(item, "id", "") or "")
        if (
            score > best_score
            or (score == best_score and hits > best_hits)
            or (score == best_score and hits == best_hits and item_id < best_id)
        ):
            best_item = item
            best_score = score
            best_hits = hits
            best_id = item_id
            best_matched = matched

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
    """Enabled-пары KB через репозиторий, затем `match()`."""
    if not kb_id:
        return None
    rows = await QaRepository(db).list_enabled(kb_id)
    if not rows:
        return None
    return match(rows, message)
