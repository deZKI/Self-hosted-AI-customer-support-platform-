"""Scripted (keyword FAQ) ответы агента (#60).

Единое место opt-in `fallback_mode=keyword`, матча по KB и failure-fallback
при сбое провайдера. Без LLM / RAG. Счётчик hits — через QaService.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from sqlalchemy.ext.asyncio import AsyncSession

import app.core.database as database
from app.modules.agents.models import Agent
from app.modules.knowledge.exports import KeywordHit, QaService, match_for_kb

logger = logging.getLogger(__name__)

# Константы дублируют Agent.* для call-sites без ORM (dict / тесты).
FALLBACK_MODE_OFF = Agent.FALLBACK_MODE_OFF
FALLBACK_MODE_KEYWORD = Agent.FALLBACK_MODE_KEYWORD
FALLBACK_MODES = Agent._FALLBACK_MODES
SCRIPTED_MODE = "scripted"
SCRIPTED_MATCHED_BY = "keyword"
RATE_LIMITED_MODE = "rate_limited"


def get_restricted_reply(
    restricted_reply: Optional[str],
    default: str,
) -> str:
    return restricted_reply or default


def fallback_mode(agent: Any) -> str:
    """Читает `agent.fallback_mode`, неизвестное → ``"off"``."""
    if agent is None:
        return FALLBACK_MODE_OFF
    resolved = getattr(agent, "resolved_fallback_mode", None)
    if callable(resolved):
        return resolved()
    if isinstance(agent, dict):
        raw = agent.get("fallback_mode")
    else:
        raw = getattr(agent, "fallback_mode", None)
    if not isinstance(raw, str):
        return FALLBACK_MODE_OFF
    normalised = raw.strip().lower()
    return normalised if normalised in FALLBACK_MODES else FALLBACK_MODE_OFF


def keyword_mode_enabled(agent: Any) -> bool:
    """Включён ли keyword fallback. Синхронно — I/O нет."""
    if agent is None:
        return False
    enabled = getattr(type(agent), "keyword_mode_enabled", None)
    if isinstance(enabled, property):
        return bool(agent.keyword_mode_enabled)
    return fallback_mode(agent) == FALLBACK_MODE_KEYWORD


async def scripted_answer(
    agent: Agent,
    message: str,
    db: Optional[AsyncSession] = None,
    *,
    force: bool = False,
) -> Optional[KeywordHit]:
    """Матч keyword FAQ; ``None`` при промахе / нет KB / нет opt-in."""
    if not force and not keyword_mode_enabled(agent):
        return None
    kb_id = getattr(agent, "kb_id", None)
    if not kb_id:
        return None
    if db is not None:
        return await match_for_kb(db, str(kb_id), message)
    async with database.AsyncSessionLocal() as short_db:
        return await match_for_kb(short_db, str(kb_id), message)


async def build_scripted_turn(
    agent: Agent,
    message: str,
    db: Optional[AsyncSession] = None,
    *,
    force: bool = False,
) -> Dict[str, Any]:
    """Payload scripted-хода: hit пары или ``restricted_reply`` при промахе."""
    # Константа ответа — в chat; ленивый импорт, чтобы не замыкать Agents↔Chat на load.
    from app.modules.chat.services.answer_quality import DEFAULT_RESTRICTED_REPLY

    hit = await scripted_answer(agent, message, db, force=force)
    if hit is not None:
        return {
            "qa_id": hit.qa_id,
            "reply": hit.answer,
            "score": hit.score,
            "matched": list(hit.matched),
            "matched_by": SCRIPTED_MATCHED_BY,
        }
    return {
        "qa_id": None,
        "reply": get_restricted_reply(
            getattr(agent, "restricted_reply", None), DEFAULT_RESTRICTED_REPLY
        ),
        "score": None,
        "matched": [],
        "matched_by": None,
    }


async def failure_scripted_turn(
    agent: Optional[Agent],
    message: str,
    restricted_reply: Optional[str],
    default: str,
    db: Optional[AsyncSession] = None,
) -> Dict[str, Any]:
    """Ответ при сбое провайдера: keyword path, иначе ``restricted_reply``/default."""
    opted_in = agent is not None and keyword_mode_enabled(agent)
    hit = await scripted_answer(agent, message, db) if opted_in else None
    if hit is not None:
        await QaService.record_scripted_hit(hit.qa_id, db)
        return {
            "reply": hit.answer,
            "mode": SCRIPTED_MODE,
            "matched_by": SCRIPTED_MATCHED_BY,
            "matched": list(hit.matched),
            "score": hit.score,
        }
    return {
        "reply": get_restricted_reply(restricted_reply, default),
        "mode": SCRIPTED_MODE if opted_in else "ai",
        "matched_by": None,
        "matched": [],
        "score": None,
    }


# Совместимые имена для exports (прежний публичный контракт тестов/роутера).
_build_scripted_turn = build_scripted_turn
_failure_scripted_turn = failure_scripted_turn
_scripted_answer = scripted_answer
