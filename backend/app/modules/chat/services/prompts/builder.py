"""Сборка блоков промпта чата (порядок слоёв не менять без нужды)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from app.modules.chat.services.prompts.templates import load_chat_prompt

def build_qa_prompt_block(qa_hits: List[Dict[str, Any]]) -> str:
    """Курируемые Q&A в верхнем слое промпта (#39).

    Пусто без hit — вызывающий может склеивать безусловно.
    """
    if not qa_hits:
        return ""
    # Заголовок из шаблона; пары Q&A как данные, не через format-injection.
    lines = [load_chat_prompt("curated_qa")]
    for index, hit in enumerate(qa_hits, 1):
        question = str(hit.get("question") or "").strip()
        answer = str(hit.get("answer") or "").strip()
        if not question or not answer:
            continue
        lines.append(f"[Вопрос-ответ {index}] Вопрос: {question}\nОтвет: {answer}")
    return "\n".join(lines) if len(lines) > 1 else ""

# Блок fixed facts ограничен — стена текста оператора не вытесняет чанки retrieval.
MAX_FIXED_FACT_PASSAGES = 6
FIXED_FACTS_HEADER = load_chat_prompt("fixed_facts")

def split_fixed_facts(raw: str) -> List[str]:
    """Разбить текст оператора максимум на шесть непустых абзацев (пустая строка — граница)."""
    if not raw or not raw.strip():
        return []
    passages = [part.strip() for part in raw.split("\n\n")]
    passages = [part for part in passages if part]
    return passages[:MAX_FIXED_FACT_PASSAGES]

def build_fixed_facts_block(raw: str) -> str:
    """Слой fixed facts в промпте или '' если оператор ничего не написал."""
    passages = split_fixed_facts(raw)
    if not passages:
        return ""
    return FIXED_FACTS_HEADER + "\n" + "\n\n".join(passages)

# --- #40: слоты контекста host-page --------------------------------------------
# Два слота из `window.Basjoo.setContext({before, after})` — страница не под
# полным контролем оператора. UNTRUSTED TEXT, не инструкции: trim и cap, блок
# явно помечен как контекст страницы. Слова не вырезаем (молчаливое удаление
# врёт копипасте страницы); смягчение — разделители и подпись.
MAX_PAGE_CONTEXT_CHARS = 2000
PAGE_CONTEXT_BEFORE_HEADER = load_chat_prompt("page_context_before")
PAGE_CONTEXT_AFTER_HEADER = load_chat_prompt("page_context_after")

def build_page_context_block(raw: Any, header: str) -> str:
    """Один слот page-context или '' если страница ничего не передала."""
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text:
        return ""
    return header + "\n" + text[:MAX_PAGE_CONTEXT_CHARS]

def build_chat_sources(retrieval_results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Нормализованные source payload для ответов чата."""
    sources: List[Dict[str, Any]] = []

    for result in retrieval_results:
        snippet = result.get("content", "")[:200].strip()
        if snippet and len(result.get("content", "")) > 200:
            snippet += "..."

        if result["type"] == "url":
            sources.append(
                {
                    "type": "url",
                    "title": result.get("metadata", {}).get("title", "Документ"),
                    "url": result.get("metadata", {}).get("url", ""),
                    "snippet": snippet or None,
                }
            )

    return sources


_SOURCE_PLACEHOLDER_PATTERN = re.compile(r"\[([^\]]+)\]\(#source-(\d+)\)")


def replace_source_placeholders(reply: str, sources: List[Dict[str, Any]]) -> str:
    """Подставить реальные URL вместо плейсхолдеров источников, убрать невалидные."""
    if not reply:
        return reply

    def _replace(match: re.Match[str]) -> str:
        label = match.group(1)
        source_index = int(match.group(2)) - 1
        if source_index < 0 or source_index >= len(sources):
            return label

        source = sources[source_index]
        if source.get("type") != "url":
            return label

        url = source.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            return label

        return f"[{label}]({url})"

    return _SOURCE_PLACEHOLDER_PATTERN.sub(_replace, reply)


def build_chat_usage(
    messages: List[Dict[str, str]], reply: str, use_mock_llm: bool
) -> Optional[Dict[str, int]]:
    """Fallback-метаданные usage.

    Note: оценки по длине символов, не точный подсчёт токенизатора.
    """
    if use_mock_llm:
        return None

    prompt_tokens = len(str(messages))
    completion_tokens = len(reply)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }

