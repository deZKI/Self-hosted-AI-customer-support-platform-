"""Публичная граница модуля `chat`.

Другие модули и app-слой импортируют только отсюда.
Загрузка ленивая (`__getattr__`), чтобы не плодить циклы импорта.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str | None]] = {
    "CHAT_TEMPLATE_NAMES": ("app.modules.chat.prompt_templates", "CHAT_TEMPLATE_NAMES"),
    "CLASSIFIABLE_STATUSES": ("app.modules.chat.outcome_classifier", "CLASSIFIABLE_STATUSES"),
    "CLASSIFY_QUIET_MINUTES": ("app.modules.chat.outcome_classifier", "CLASSIFY_QUIET_MINUTES"),
    "ChatAttachment": ("app.modules.chat.models", "ChatAttachment"),
    "ChatMessage": ("app.modules.chat.models", "ChatMessage"),
    "ChatMessageRepository": ("app.modules.chat.repositories", "ChatMessageRepository"),
    "ChatRequest": ("app.modules.chat.schemas", "ChatRequest"),
    "ChatSession": ("app.modules.chat.models", "ChatSession"),
    "ChatSessionRepository": ("app.modules.chat.repositories", "ChatSessionRepository"),
    "Classification": ("app.modules.chat.outcome_classifier", "Classification"),
    "DEFAULT_CLASSIFIER": ("app.modules.chat.outcome_classifier", "DEFAULT_CLASSIFIER"),
    "DEFAULT_EMPTY_ANSWER_REPLY": ("app.modules.chat.answer_quality", "DEFAULT_EMPTY_ANSWER_REPLY"),
    "DEFAULT_RATE_LIMIT_REPLY": ("app.modules.chat.answer_quality", "DEFAULT_RATE_LIMIT_REPLY"),
    "DEFAULT_RESTRICTED_REPLY": ("app.modules.chat.answer_quality", "DEFAULT_RESTRICTED_REPLY"),
    "DIGEST_HEX_LENGTH": ("app.modules.chat.visitor_identity", "DIGEST_HEX_LENGTH"),
    "FIXED_FACTS_HEADER": ("app.modules.chat.router", "FIXED_FACTS_HEADER"),
    "HistoryCleanupScheduler": ("app.modules.chat.scheduler", "HistoryCleanupScheduler"),
    "IDENTITY_MISMATCH": ("app.modules.chat.visitor_identity", "IDENTITY_MISMATCH"),
    "KeywordHit": ("app.modules.chat.keyword_fallback", "KeywordHit"),
    "MACRO_BODY_MAX_LENGTH": ("app.modules.chat.macro_schemas", "MACRO_BODY_MAX_LENGTH"),
    "MACRO_NAME_MAX_LENGTH": ("app.modules.chat.macro_schemas", "MACRO_NAME_MAX_LENGTH"),
    "MAX_PAGE_CONTEXT_CHARS": ("app.modules.chat.router", "MAX_PAGE_CONTEXT_CHARS"),
    "MIN_KEYWORD_LENGTH": ("app.modules.chat.keyword_fallback", "MIN_KEYWORD_LENGTH"),
    "OUTCOMES": ("app.modules.chat.outcome_classifier", "OUTCOMES"),
    "OutcomeClassifierScheduler": ("app.modules.chat.scheduler", "OutcomeClassifierScheduler"),
    "PAGE_CONTEXT_AFTER_HEADER": ("app.modules.chat.router", "PAGE_CONTEXT_AFTER_HEADER"),
    "PAGE_CONTEXT_BEFORE_HEADER": ("app.modules.chat.router", "PAGE_CONTEXT_BEFORE_HEADER"),
    "ReplyMacro": ("app.modules.chat.models", "ReplyMacro"),
    "SessionAutoCloseScheduler": ("app.modules.chat.scheduler", "SessionAutoCloseScheduler"),
    "SessionSnapshot": ("app.modules.chat.outcome_classifier", "SessionSnapshot"),
    "UNANSWERED_MIN_QUESTION_CHARS": ("app.modules.chat.answer_quality", "UNANSWERED_MIN_QUESTION_CHARS"),
    "answer_quality": ("app.modules.chat.answer_quality", None),
    "attachment_service": ("app.modules.chat.attachment_service", None),
    "attachments_router": ("app.modules.chat.attachments_router", "router"),
    "away_message": ("app.modules.chat.business_hours", "away_message"),
    "build_fixed_facts_block": ("app.modules.chat.router", "build_fixed_facts_block"),
    "build_page_context_block": ("app.modules.chat.router", "build_page_context_block"),
    "build_qa_prompt_block": ("app.modules.chat.router", "build_qa_prompt_block"),
    "build_visitor_identity": ("app.modules.chat.visitor_identity", "build_visitor_identity"),
    "classify_snapshot": ("app.modules.chat.outcome_classifier", "classify_snapshot"),
    "clear_prompt_cache": ("app.modules.chat.prompt_templates", "clear_prompt_cache"),
    "compute_confidence": ("app.modules.chat.answer_quality", "compute_confidence"),
    "compute_identity_digest": ("app.modules.chat.visitor_identity", "compute_identity_digest"),
    "config_payload": ("app.modules.chat.business_hours", "config_payload"),
    "get_safe_stream_error_message": ("app.modules.chat.router", "get_safe_stream_error_message"),
    "get_stream_error_code": ("app.modules.chat.router", "get_stream_error_code"),
    "history_cleanup_scheduler": ("app.modules.chat.scheduler", "history_cleanup_scheduler"),
    "identity_required": ("app.modules.chat.visitor_identity", "identity_required"),
    "is_online": ("app.modules.chat.business_hours", "is_online"),
    "is_real_question": ("app.modules.chat.answer_quality", "is_real_question"),
    "keyword_mode_enabled": ("app.modules.chat.keyword_fallback", "keyword_mode_enabled"),
    "load_chat_prompt": ("app.modules.chat.prompt_templates", "load_chat_prompt"),
    "load_prompt": ("app.modules.chat.prompt_templates", "load_prompt"),
    "looks_like_fallback": ("app.modules.chat.answer_quality", "looks_like_fallback"),
    "macros_router": ("app.modules.chat.macros_router", "router"),
    "match": ("app.modules.chat.keyword_fallback", "match"),
    "match_for_kb": ("app.modules.chat.keyword_fallback", "match_for_kb"),
    "next_transition": ("app.modules.chat.business_hours", "next_transition"),
    "normalize": ("app.modules.chat.keyword_fallback", "normalize"),
    "outcome_classifier_scheduler": ("app.modules.chat.scheduler", "outcome_classifier_scheduler"),
    "prepare_chat_request": ("app.modules.chat.router", "prepare_chat_request"),
    "provider_configured": ("app.modules.chat.outcome_classifier", "provider_configured"),
    "replace_source_placeholders": ("app.modules.chat.router", "replace_source_placeholders"),
    "requires_provider": ("app.modules.chat.outcome_classifier", "requires_provider"),
    "resolve_admin_chat_session": ("app.modules.chat.router", "resolve_admin_chat_session"),
    "router": ("app.modules.chat.router", "router"),
    "session_auto_close_scheduler": ("app.modules.chat.scheduler", "session_auto_close_scheduler"),
    "should_ai_answer": ("app.modules.chat.session_state", "should_ai_answer"),
    "snapshot_from_rows": ("app.modules.chat.outcome_classifier", "snapshot_from_rows"),
    "spam_check": ("app.modules.chat.spam_check", None),
    "transcript_service": ("app.modules.chat.transcript_service", None),
    "verify_visitor_identity": ("app.modules.chat.visitor_identity", "verify_visitor_identity"),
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
