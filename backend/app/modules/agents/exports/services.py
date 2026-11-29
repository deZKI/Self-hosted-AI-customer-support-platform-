"""Публичные сервисы модуля agents."""

from app.modules.agents.business_hours import away_message, is_online
from app.modules.agents.deps import (
    enforce_signed_visitor_identity,
    enforce_widget_origin_whitelist,
    require_agent_for_admin,
    require_bound_kb,
    require_workspace_super_for_agent,
)
from app.modules.agents.entities import AgentConfig
from app.modules.agents.exceptions import (
    AGENT_PAUSED_CODE,
    AGENT_PAUSED_DETAIL,
    API_KEY_MISSING_CODE,
    AgentHTTPError,
    IDENTITY_MISMATCH_DETAIL,
    WIDGET_ORIGIN_NOT_ALLOWED_CODE,
    WIDGET_ORIGIN_NOT_ALLOWED_DETAIL,
    agent_deleted_gone,
    agent_paused_forbidden,
    api_key_missing_bad_request,
)
from app.modules.agents.procedure_service import (
    build_procedure_block,
    resolve_active_procedure,
)
from app.modules.agents.prompt_templates import load_default_system_prompt
from app.modules.agents.scripted import (
    RATE_LIMITED_MODE,
    SCRIPTED_MODE,
    build_scripted_turn,
    failure_scripted_turn,
    fallback_mode,
    get_restricted_reply,
    keyword_mode_enabled,
)
from app.modules.agents.service import (
    AgentService,
    build_agent_config,
    build_agent_config_with_stats,
    get_agent_plaintext_keys,
)

__all__ = [
    "AGENT_PAUSED_CODE",
    "AGENT_PAUSED_DETAIL",
    "API_KEY_MISSING_CODE",
    "AgentConfig",
    "AgentHTTPError",
    "AgentService",
    "IDENTITY_MISMATCH_DETAIL",
    "RATE_LIMITED_MODE",
    "SCRIPTED_MODE",
    "WIDGET_ORIGIN_NOT_ALLOWED_CODE",
    "WIDGET_ORIGIN_NOT_ALLOWED_DETAIL",
    "agent_deleted_gone",
    "agent_paused_forbidden",
    "api_key_missing_bad_request",
    "away_message",
    "build_agent_config",
    "build_agent_config_with_stats",
    "build_procedure_block",
    "build_scripted_turn",
    "enforce_signed_visitor_identity",
    "enforce_widget_origin_whitelist",
    "failure_scripted_turn",
    "fallback_mode",
    "get_agent_plaintext_keys",
    "get_restricted_reply",
    "is_online",
    "keyword_mode_enabled",
    "load_default_system_prompt",
    "require_agent_for_admin",
    "require_bound_kb",
    "require_workspace_super_for_agent",
    "resolve_active_procedure",
]
