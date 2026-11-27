"""Публичная граница модуля `chat`.

Явно грузятся только ORM-модели и wire-схемы без тяжёлых зависимостей.
Остальное — через `__getattr__`: Agents/Knowledge/HTTP замыкают цикл при
eager-импорте (`agents.repository → chat.exports → … → agents.exports`).
Цикл не маскируется: листовой слой отделён от слоя, тянущего соседние модули.
"""

from __future__ import annotations

import importlib
from typing import Any

from app.modules.chat.models import (
    ChatAttachment,
    ChatMessage,
    ChatSession,
    ReplyMacro,
)
from app.modules.chat.schemas import (
    MACRO_BODY_MAX_LENGTH,
    MACRO_NAME_MAX_LENGTH,
    ChatRequest,
)

_LAZY: dict[str, tuple[str, str | None]] = {
    "CHAT_TEMPLATE_NAMES": ("app.modules.chat.services.prompts.templates", "CHAT_TEMPLATE_NAMES"),
    "CLASSIFIABLE_STATUSES": ("app.modules.chat.services.outcome_classifier", "CLASSIFIABLE_STATUSES"),
    "CLASSIFY_QUIET_MINUTES": ("app.modules.chat.services.outcome_classifier", "CLASSIFY_QUIET_MINUTES"),
    "ChatAttachmentRepository": ("app.modules.chat.repositories", "ChatAttachmentRepository"),
    "ChatMessageRepository": ("app.modules.chat.repositories", "ChatMessageRepository"),
    "ChatSessionRepository": ("app.modules.chat.repositories", "ChatSessionRepository"),
    "Classification": ("app.modules.chat.services.outcome_classifier", "Classification"),
    "DEFAULT_CLASSIFIER": ("app.modules.chat.services.outcome_classifier", "DEFAULT_CLASSIFIER"),
    "DEFAULT_EMPTY_ANSWER_REPLY": ("app.modules.chat.services.answer_quality", "DEFAULT_EMPTY_ANSWER_REPLY"),
    "DEFAULT_RATE_LIMIT_REPLY": ("app.modules.chat.services.answer_quality", "DEFAULT_RATE_LIMIT_REPLY"),
    "DEFAULT_RESTRICTED_REPLY": ("app.modules.chat.services.answer_quality", "DEFAULT_RESTRICTED_REPLY"),
    "DIGEST_HEX_LENGTH": ("app.modules.chat.services.visitor_identity", "DIGEST_HEX_LENGTH"),
    "FIXED_FACTS_HEADER": ("app.modules.chat.services.prompts.builder", "FIXED_FACTS_HEADER"),
    "HistoryCleanupScheduler": ("app.modules.chat.scheduler", "HistoryCleanupScheduler"),
    "IDENTITY_MISMATCH": ("app.modules.chat.services.visitor_identity", "IDENTITY_MISMATCH"),
    "KeywordHit": ("app.modules.chat.services.keyword_fallback", "KeywordHit"),
    "MAX_PAGE_CONTEXT_CHARS": ("app.modules.chat.services.prompts.builder", "MAX_PAGE_CONTEXT_CHARS"),
    "MIN_KEYWORD_LENGTH": ("app.modules.chat.services.keyword_fallback", "MIN_KEYWORD_LENGTH"),
    "MacroRepository": ("app.modules.chat.repositories", "MacroRepository"),
    "OUTCOMES": ("app.modules.chat.services.outcome_classifier", "OUTCOMES"),
    "OutcomeClassifierScheduler": ("app.modules.chat.scheduler", "OutcomeClassifierScheduler"),
    "PAGE_CONTEXT_AFTER_HEADER": ("app.modules.chat.services.prompts.builder", "PAGE_CONTEXT_AFTER_HEADER"),
    "PAGE_CONTEXT_BEFORE_HEADER": ("app.modules.chat.services.prompts.builder", "PAGE_CONTEXT_BEFORE_HEADER"),
    "SessionAutoCloseScheduler": ("app.modules.chat.scheduler", "SessionAutoCloseScheduler"),
    "SessionSnapshot": ("app.modules.chat.services.outcome_classifier", "SessionSnapshot"),
    "UNANSWERED_MIN_QUESTION_CHARS": ("app.modules.chat.services.answer_quality", "UNANSWERED_MIN_QUESTION_CHARS"),
    "VisitorDataRepository": ("app.modules.chat.repositories", "VisitorDataRepository"),
    "admin_sessions_router": ("app.modules.chat.routers", "admin_sessions_router"),
    "answer_quality": ("app.modules.chat.services.answer_quality", None),
    "api_router": ("app.modules.chat.routers", "api_router"),
    "attachment_service": ("app.modules.chat.services.attachments", None),
    "attachments_router": ("app.modules.chat.routers", "attachments_router"),
    "away_message": ("app.modules.chat.services.business_hours", "away_message"),
    "build_fixed_facts_block": ("app.modules.chat.services.prompts.builder", "build_fixed_facts_block"),
    "build_page_context_block": ("app.modules.chat.services.prompts.builder", "build_page_context_block"),
    "build_qa_prompt_block": ("app.modules.chat.services.prompts.builder", "build_qa_prompt_block"),
    "build_visitor_identity": ("app.modules.chat.services.visitor_identity", "build_visitor_identity"),
    "chat_router": ("app.modules.chat.routers", "chat_router"),
    "classify_snapshot": ("app.modules.chat.services.outcome_classifier", "classify_snapshot"),
    "clear_prompt_cache": ("app.modules.chat.services.prompts.templates", "clear_prompt_cache"),
    "compute_confidence": ("app.modules.chat.services.answer_quality", "compute_confidence"),
    "compute_identity_digest": ("app.modules.chat.services.visitor_identity", "compute_identity_digest"),
    "config_payload": ("app.modules.chat.services.business_hours", "config_payload"),
    "get_safe_stream_error_message": ("app.modules.chat.services.streaming", "get_safe_stream_error_message"),
    "get_stream_error_code": ("app.modules.chat.services.streaming", "get_stream_error_code"),
    "history_cleanup_scheduler": ("app.modules.chat.scheduler", "history_cleanup_scheduler"),
    "identity_required": ("app.modules.chat.services.visitor_identity", "identity_required"),
    "is_online": ("app.modules.chat.services.business_hours", "is_online"),
    "is_real_question": ("app.modules.chat.services.answer_quality", "is_real_question"),
    "keyword_mode_enabled": ("app.modules.chat.services.keyword_fallback", "keyword_mode_enabled"),
    "load_chat_prompt": ("app.modules.chat.services.prompts.templates", "load_chat_prompt"),
    "load_prompt": ("app.modules.chat.services.prompts.templates", "load_prompt"),
    "looks_like_fallback": ("app.modules.chat.services.answer_quality", "looks_like_fallback"),
    "macros_router": ("app.modules.chat.routers", "macros_router"),
    "match": ("app.modules.chat.services.keyword_fallback", "match"),
    "match_for_kb": ("app.modules.chat.services.keyword_fallback", "match_for_kb"),
    "next_transition": ("app.modules.chat.services.business_hours", "next_transition"),
    "normalize": ("app.modules.chat.services.keyword_fallback", "normalize"),
    "outcome_classifier_scheduler": ("app.modules.chat.scheduler", "outcome_classifier_scheduler"),
    "prepare_chat_request": ("app.modules.chat.services.chat", "prepare_chat_request"),
    "provider_configured": ("app.modules.chat.services.outcome_classifier", "provider_configured"),
    "replace_source_placeholders": ("app.modules.chat.services.prompts.builder", "replace_source_placeholders"),
    "requires_provider": ("app.modules.chat.services.outcome_classifier", "requires_provider"),
    "resolve_admin_chat_session": ("app.modules.chat.services.sessions", "resolve_admin_chat_session"),
    "router": ("app.modules.chat.routers", "api_router"),
    "session_auto_close_scheduler": ("app.modules.chat.scheduler", "session_auto_close_scheduler"),
    "sessions_router": ("app.modules.chat.routers", "sessions_router"),
    "should_ai_answer": ("app.modules.chat.services.handoff", "should_ai_answer"),
    "snapshot_from_rows": ("app.modules.chat.services.outcome_classifier", "snapshot_from_rows"),
    "spam_check": ("app.modules.chat.services.spam_check", None),
    "transcript_service": ("app.modules.chat.services.transcripts", None),
    "verify_visitor_identity": ("app.modules.chat.services.visitor_identity", "verify_visitor_identity"),
}

__all__ = [
    "ChatAttachment",
    "ChatMessage",
    "ChatRequest",
    "ChatSession",
    "ReplyMacro",
    "MACRO_BODY_MAX_LENGTH",
    "MACRO_NAME_MAX_LENGTH",
    *sorted(_LAZY),
]


def __getattr__(name: str) -> Any:
    try:
        module_path, attr = _LAZY[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc
    module = importlib.import_module(module_path)
    value = module if attr is None else getattr(module, attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
