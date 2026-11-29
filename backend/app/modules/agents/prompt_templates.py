"""Шаблоны system prompt персон для новых агентов."""

from __future__ import annotations

from pathlib import Path

from app.modules.chat.exports import load_prompt

_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

PERSONA_TEMPLATE_NAMES = frozenset(
    {
        "default",
        "customer_support",
        "sales",
    }
)

# persona_type из API → stem файла шаблона
PERSONA_FILE_BY_TYPE = {
    "general": "default",
    "customer-service": "customer_support",
    "sales": "sales",
}


def load_persona_prompt(persona_type: str) -> str:
    """Загрузить встроенный (RU) system prompt для пресета персоны."""
    name = PERSONA_FILE_BY_TYPE.get(persona_type)
    if name is None:
        raise ValueError(f"Unknown persona type: {persona_type!r}")
    return load_prompt(
        name,
        directory=_PROMPTS_DIR,
        whitelist=PERSONA_TEMPLATE_NAMES,
    )


def load_default_system_prompt() -> str:
    """System prompt по умолчанию, если у агента ничего не задано."""
    return load_persona_prompt("general")


# Пресеты персон (только на бэкенде; фронт не видит текст целиком).
PERSONA_PRESETS = {
    "general": load_persona_prompt("general"),
    "customer-service": load_persona_prompt("customer-service"),
    "sales": load_persona_prompt("sales"),
}
