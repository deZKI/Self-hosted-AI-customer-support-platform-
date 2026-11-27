"""Сигналы качества ответа (#42): «был ли вопрос реально закрыт?».

Один модуль владеет всем правилом, чтобы конвейер чата, очередь админки и тесты
не расходились:

* `is_real_question` — порог ≥15 символов. «привет» и «спасибо» — болтовня,
  не unanswered для триажа оператором.
* `compute_confidence` — лучший доступный сигнал retrieval, 0..1, или
  `None`, если ничего не извлекли. `None` — «нет сигнала», UI показывает тире;
  намеренно *не* `0.0` (иначе «уверен, что не матчилось» выше слабого чанка 0.02).
* `looks_like_fallback` — модель ответила `restricted_reply` или одной из
  встроенных фраз, т.е. по сути не ответила.

Встроенные фразы живут здесь один раз. `api/v1/endpoints.py` импортирует их,
не дублируя литералы в каждой точке fallback.
"""

from __future__ import annotations

import math
import re
from typing import Iterable, Optional

#: Вопросу нужно столько непробельных символов для триажа. Ниже — приветствие,
#: эмодзи или однословное «спасибо».
UNANSWERED_MIN_QUESTION_CHARS = 15

#: Ниже этого — низкая уверенность для фильтра списка сессий и бейджа транскрипта.
#: Общая константа, чтобы бэкенд и SPA не спорили о «слабых» строках.
LOW_CONFIDENCE_THRESHOLD = 0.5

#: У агента нет `restricted_reply`, провайдер упал.
DEFAULT_RESTRICTED_REPLY = (
    "Извините, сервис временно недоступен. Попробуйте позже."
)

#: Провайдер не вернул ничего.
DEFAULT_EMPTY_ANSWER_REPLY = (
    "Извините, сейчас не могу ответить на этот вопрос. Попробуйте переформулировать."
)

#: Вместо модели сработал лимит сообщений в минуту.
DEFAULT_RATE_LIMIT_REPLY = (
    "Извините, сервис временно ограничен. Попробуйте позже."
)

#: Все встроенные фразы «модель не ответила». `looks_like_fallback` сравнивает
#: со всеми, включая пустой `restricted_reply` у тенанта.
BUILTIN_FALLBACK_REPLIES: tuple[str, ...] = (
    DEFAULT_RESTRICTED_REPLY,
    DEFAULT_EMPTY_ANSWER_REPLY,
    DEFAULT_RATE_LIMIT_REPLY,
)

_WHITESPACE = re.compile(r"\s+")


def normalize_text(text: Optional[str]) -> str:
    """Обрезка, схлопывание пробелов, lowercase."""
    if not text:
        return ""
    return _WHITESPACE.sub(" ", text).strip().lower()


def non_whitespace_length(text: Optional[str]) -> int:
    """Символы без пробелов — что считает правило 15 символов."""
    if not text:
        return 0
    return len("".join(text.split()))


def is_real_question(text: Optional[str]) -> bool:
    """>= 15 непробельных. «hi» / «thanks» в unanswered не попадают."""
    return non_whitespace_length(text) >= UNANSWERED_MIN_QUESTION_CHARS


def _clean_scores(scores: Iterable[object]) -> list[float]:
    """Только конечные float; отсутствующий/мусорный score не сигнал."""
    cleaned: list[float] = []
    for score in scores or []:
        try:
            value = float(score)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            cleaned.append(value)
    return cleaned


def compute_confidence(
    *,
    kb_scores: Iterable[object],
    qa_scores: Iterable[object],
) -> Optional[float]:
    """Лучший сигнал retrieval, 0..1, или None, если ничего не извлекли.

    Попадание в курируемый Q&A сильнее чанка — ответ оператора на тот же вопрос;
    при наличии Q&A он побеждает.
    """
    qa = _clean_scores(qa_scores)
    if qa:
        return max(0.0, min(1.0, max(qa)))
    kb = _clean_scores(kb_scores)
    if kb:
        return max(0.0, min(1.0, max(kb)))
    return None


def looks_like_fallback(
    answer: Optional[str], restricted_reply: Optional[str]
) -> bool:
    """True, если ответ — fallback-фраза, т.е. модель по сути не ответила.

    Сравнение с `restricted_reply` агента и встроенными фразами.
    Пустой/None ответ считается fallback.
    """
    normalized = normalize_text(answer)
    if not normalized:
        return True

    candidates = list(BUILTIN_FALLBACK_REPLIES)
    if restricted_reply:
        candidates.append(restricted_reply)
    return any(normalize_text(candidate) == normalized for candidate in candidates)