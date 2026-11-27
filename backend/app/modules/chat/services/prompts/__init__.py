"""Промпты чата: загрузка шаблонов и сборка блоков."""

from app.modules.chat.services.prompts.builder import (
    FIXED_FACTS_HEADER,
    MAX_FIXED_FACT_PASSAGES,
    MAX_PAGE_CONTEXT_CHARS,
    PAGE_CONTEXT_AFTER_HEADER,
    PAGE_CONTEXT_BEFORE_HEADER,
    build_chat_sources,
    build_chat_usage,
    build_fixed_facts_block,
    build_page_context_block,
    build_qa_prompt_block,
    replace_source_placeholders,
    split_fixed_facts,
)
from app.modules.chat.services.prompts.templates import (
    CHAT_TEMPLATE_NAMES,
    clear_prompt_cache,
    load_chat_prompt,
    load_prompt,
)

__all__ = [
    "CHAT_TEMPLATE_NAMES",
    "FIXED_FACTS_HEADER",
    "MAX_FIXED_FACT_PASSAGES",
    "MAX_PAGE_CONTEXT_CHARS",
    "PAGE_CONTEXT_AFTER_HEADER",
    "PAGE_CONTEXT_BEFORE_HEADER",
    "build_chat_sources",
    "build_chat_usage",
    "build_fixed_facts_block",
    "build_page_context_block",
    "build_qa_prompt_block",
    "clear_prompt_cache",
    "load_chat_prompt",
    "load_prompt",
    "replace_source_placeholders",
    "split_fixed_facts",
]
