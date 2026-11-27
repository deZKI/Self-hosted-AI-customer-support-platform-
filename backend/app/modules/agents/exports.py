"""Публичная граница модуля `agents`.

Другие модули и app-слой импортируют только отсюда.
Загрузка ленивая (`__getattr__`), чтобы не плодить циклы импорта.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str | None]] = {
    "away_message": ("app.modules.agents.business_hours", "away_message"),
    "config_payload": ("app.modules.agents.business_hours", "config_payload"),
    "is_online": ("app.modules.agents.business_hours", "is_online"),
    "next_transition": ("app.modules.agents.business_hours", "next_transition"),

    "AGENT_PAUSED_DETAIL": ("app.modules.agents.exceptions", "AGENT_PAUSED_DETAIL"),
    "Agent": ("app.modules.agents.models", "Agent"),
    "AgentConfig": ("app.modules.agents.entities", "AgentConfig"),
    "AgentHTTPError": ("app.modules.agents.exceptions", "AgentHTTPError"),
    "AgentMember": ("app.modules.agents.models", "AgentMember"),
    "AgentRepository": ("app.modules.agents.repository", "AgentRepository"),
    "FORM_CONFIG_ATTRS": ("app.modules.agents.procedure_service", "FORM_CONFIG_ATTRS"),
    "IDENTITY_MISMATCH_DETAIL": ("app.modules.agents.exceptions", "IDENTITY_MISMATCH_DETAIL"),
    "PERSONA_PRESETS": ("app.modules.agents.deps", "PERSONA_PRESETS"),
    "PERSONA_TEMPLATE_NAMES": ("app.modules.agents.prompt_templates", "PERSONA_TEMPLATE_NAMES"),
    "Procedure": ("app.modules.agents.models", "Procedure"),
    "RATE_LIMITED_MODE": ("app.modules.agents.deps", "RATE_LIMITED_MODE"),
    "SCRIPTED_MODE": ("app.modules.agents.deps", "SCRIPTED_MODE"),
    "STREAM_FIRST_TOKEN_TIMEOUT_SECONDS": ("app.modules.agents.deps", "STREAM_FIRST_TOKEN_TIMEOUT_SECONDS"),
    "STREAM_MAX_DURATION_SECONDS": ("app.modules.agents.deps", "STREAM_MAX_DURATION_SECONDS"),
    "TRANSCRIPT_ALREADY_SENT": ("app.modules.agents.deps", "TRANSCRIPT_ALREADY_SENT"),
    "TRANSCRIPT_NO_CONTACT_EMAIL": ("app.modules.agents.deps", "TRANSCRIPT_NO_CONTACT_EMAIL"),
    "TRANSCRIPT_SENT": ("app.modules.agents.deps", "TRANSCRIPT_SENT"),
    "WIDGET_ORIGIN_NOT_ALLOWED_CODE": ("app.modules.agents.exceptions", "WIDGET_ORIGIN_NOT_ALLOWED_CODE"),
    "WIDGET_ORIGIN_NOT_ALLOWED_DETAIL": ("app.modules.agents.exceptions", "WIDGET_ORIGIN_NOT_ALLOWED_DETAIL"),
    "_build_scripted_turn": ("app.modules.agents.deps", "_build_scripted_turn"),
    "_failure_scripted_turn": ("app.modules.agents.deps", "_failure_scripted_turn"),
    "_wants_keyword_fallback": ("app.modules.agents.deps", "_wants_keyword_fallback"),
    "agent_paused_forbidden": ("app.modules.agents.exceptions", "agent_paused_forbidden"),
    "agent_purge_scheduler": ("app.modules.agents.scheduler", "agent_purge_scheduler"),
    "api_key_missing_bad_request": ("app.modules.agents.exceptions", "api_key_missing_bad_request"),
    "available_channel_actions": ("app.modules.agents.procedure_service", "available_channel_actions"),
    "build_agent_config": ("app.modules.agents.deps", "build_agent_config"),
    "build_agent_config_with_stats": ("app.modules.agents.deps", "build_agent_config_with_stats"),
    "build_procedure_block": ("app.modules.agents.procedure_service", "build_procedure_block"),
    "enforce_signed_visitor_identity": ("app.modules.agents.deps", "enforce_signed_visitor_identity"),
    "enforce_widget_origin_whitelist": ("app.modules.agents.deps", "enforce_widget_origin_whitelist"),
    "fallback_mode": ("app.modules.agents.deps", "fallback_mode"),
    "keyword_mode_enabled": ("app.modules.agents.deps", "keyword_mode_enabled"),
    "get_agent_plaintext_keys": ("app.modules.agents.deps", "get_agent_plaintext_keys"),
    "get_restricted_reply": ("app.modules.agents.deps", "get_restricted_reply"),
    "load_default_system_prompt": ("app.modules.agents.prompt_templates", "load_default_system_prompt"),
    "load_persona_prompt": ("app.modules.agents.prompt_templates", "load_persona_prompt"),
    "logger": ("app.modules.agents.deps", "logger"),
    "record_scripted_hit": ("app.modules.agents.deps", "record_scripted_hit"),
    "require_agent_for_admin": ("app.modules.agents.deps", "require_agent_for_admin"),
    "require_bound_kb": ("app.modules.agents.deps", "require_bound_kb"),
    "require_workspace_super_for_agent": ("app.modules.agents.deps", "require_workspace_super_for_agent"),
    "resolve_active_procedure": ("app.modules.agents.procedure_service", "resolve_active_procedure"),
    "router": ("app.modules.agents.router", "router"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    try:
        module_path, attr = _EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc
    module = importlib.import_module(module_path)
    value = module if attr is None else getattr(module, attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))
