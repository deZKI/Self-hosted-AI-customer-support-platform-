"""Процедуры (#39): один человекочитаемый шаг за ход, правило «пропустить всю процедуру».

Процедура — упорядоченный список шагов. Боту велят выполнить ровно один шаг за
ход и ждать посетителя. Правило от вендоров: если *любой* шаг требует действия,
которого канал не умеет, вся процедура пропускается — не наполовину — форма
шага 2 без ссылки шага 1 хуже, чем отсутствие процедуры.

Состояние в `ChatSession.active_procedure_id` / `procedure_step` — шаг
продвигается детерминированно, а не выводится заново из порядка сообщений.
"""

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.models import Agent, Procedure
from app.modules.chat.models import ChatSession

logger = logging.getLogger(__name__)

# Действия канала chat. `link` всегда; `form` — если у agent включена форма посетителя.
# На agent есть `prechat_mode` (`off` | `optional` | `required`): `form` при любом не-`off`.
# Читаем attr-by-attr; без колонки — «не настроено», старая строка не роняет chat.
ALWAYS_AVAILABLE_ACTIONS = frozenset({"link"})
FORM_CONFIG_ATTRS = ("prechat_mode",)
FORM_OFF_VALUES = frozenset({"", "off"})

def available_channel_actions(agent: Agent | None) -> set[str]:
    """Действия, доступные каналу посетителя сейчас."""
    actions = set(ALWAYS_AVAILABLE_ACTIONS)
    for attr in FORM_CONFIG_ATTRS:
        value = getattr(agent, attr, None)
        if value is None:
            continue
        if str(value).strip().lower() not in FORM_OFF_VALUES:
            actions.add("form")
            break
    return actions

def _normalise_steps(steps: Any) -> list[dict[str, Any]]:
    """Привести JSON-колонку к `[{"text", "requires_action"}]`.

    Битая строка не должна ронять chat: пустые/невалидные шаги отбрасываются.
    """
    if not isinstance(steps, list):
        return []
    normalised: list[dict[str, Any]] = []
    for raw in steps:
        if isinstance(raw, str):
            text = raw.strip()
            if text:
                normalised.append({"text": text, "requires_action": None})
            continue
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or "").strip()
        if not text:
            continue
        action = raw.get("requires_action")
        normalised.append(
            {
                "text": text,
                "requires_action": str(action) if action else None,
            }
        )
    return normalised

def unsupported_action(procedure: Procedure, actions: set[str]) -> str | None:
    """Первый `requires_action`, недоступный каналу, или None."""
    for step in _normalise_steps(procedure.steps):
        required = step.get("requires_action")
        if required and required not in actions:
            return required
    return None

async def select_procedure(db: AsyncSession, agent_id: str) -> Procedure | None:
    """Первая включённая процедура агента, старейшая."""
    result = await db.execute(
        select(Procedure)
        .where(Procedure.agent_id == agent_id, Procedure.enabled.is_(True))
        .order_by(Procedure.created_at.asc(), Procedure.id.asc())
        .limit(1)
    )
    return result.scalars().first()

def build_procedure_block(procedure: Procedure, step_index: int) -> str:
    """Нумерованные шаги и правило одного шага за ход."""
    from app.modules.chat.prompt_templates import load_chat_prompt

    steps = _normalise_steps(procedure.steps)
    # Шаблон — инструкция; тексты шагов добавляются как данные.
    header = load_chat_prompt(
        "procedure",
        procedure_name=procedure.name,
        step_count=len(steps),
        current_step=step_index + 1,
    )
    lines = [header]
    for index, step in enumerate(steps, 1):
        lines.append(f"{index}. {step['text']}")
    return "\n".join(lines)

def _clear_session_procedure(session: ChatSession) -> None:
    session.active_procedure_id = None
    session.procedure_step = 0

async def resolve_active_procedure(
    db: AsyncSession,
    session: ChatSession | None,
    agent: Agent,
) -> str:
    """Блок процедуры для вставки в этот ход ('' если не применимо).

    При привязке — шаг 1, `procedure_step` = 1; далее следующий шаг за ход.
    После последнего — сброс полей, без вечного «залипания» процедуры.
    """
    if session is None or not getattr(agent, "id", None):
        return ""

    procedure = await select_procedure(db, agent.id)
    if not procedure:
        if getattr(session, "active_procedure_id", None):
            _clear_session_procedure(session)
            await db.commit()
        return ""

    steps = _normalise_steps(procedure.steps)
    if not steps:
        return ""

    # Шаг с действием, которого нет у канала, убивает всю процедуру.
    missing = unsupported_action(procedure, available_channel_actions(agent))
    if missing:
        logger.info(
            "Процедура %s ('%s') пропущена для агента %s: шаг требует недоступное действие %r "
            "(канал предоставляет %s)",
            procedure.id,
            procedure.name,
            agent.id,
            missing,
            sorted(available_channel_actions(agent)),
            extra={"event": "procedure.skipped", "agent_id": agent.id, "error_code": "unavailable_action"},
        )
        if getattr(session, "active_procedure_id", None) == procedure.id:
            _clear_session_procedure(session)
            await db.commit()
        return ""

    attached_to = getattr(session, "active_procedure_id", None)
    step_index = int(getattr(session, "procedure_step", 0) or 0)

    if attached_to != procedure.id:
        # Новая привязка (или agent сменил procedure): с шага 1.
        step_index = 0

    if step_index >= len(steps):
        # Все шаги пройдены: отвязка, без перезапуска сценария.
        _clear_session_procedure(session)
        await db.commit()
        return ""

    block = build_procedure_block(procedure, step_index)
    session.active_procedure_id = procedure.id
    session.procedure_step = step_index + 1
    session.updated_at = datetime.now(timezone.utc)
    await db.commit()
    logger.info(
        "Процедура %s: шаг %s/%s внедрён для сессии %s",
        procedure.id,
        step_index + 1,
        len(steps),
        getattr(session, "id", "?"),
        extra={"event": "procedure.step.injected", "session_id": getattr(session, "id", None)},
    )
    return block
