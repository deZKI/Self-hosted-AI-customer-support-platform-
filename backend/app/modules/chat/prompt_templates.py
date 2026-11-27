"""Safe loader for built-in chat prompt templates.

Templates live next to this package (`prompts/*.md`), never under cwd.
Only whitelisted names can be loaded — no path traversal from caller input.
User / RAG content is concatenated in Python; it is never format-injected.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Mapping

_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

CHAT_TEMPLATE_NAMES = frozenset(
    {
        "rag_context",
        "citations",
        "fixed_facts",
        "curated_qa",
        "procedure",
        "attachments",
        "page_context_before",
        "page_context_after",
        "no_answer",
    }
)


class _FormatDict(dict):
    """Leave unknown `{placeholders}` untouched instead of raising KeyError."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _resolve_path(name: str, directory: Path, whitelist: frozenset[str]) -> Path:
    if name not in whitelist:
        raise ValueError(f"Unknown prompt template: {name!r}")
    path = (directory / f"{name}.md").resolve()
    if not str(path).startswith(str(directory.resolve())):
        raise ValueError(f"Prompt template path escapes package dir: {name!r}")
    if not path.is_file():
        raise FileNotFoundError(f"Prompt template missing: {path}")
    return path


@lru_cache(maxsize=64)
def _read_template(path_str: str) -> str:
    return Path(path_str).read_text(encoding="utf-8").strip()


def load_prompt(
    name: str,
    *,
    directory: Path | None = None,
    whitelist: frozenset[str] | None = None,
    params: Mapping[str, object] | None = None,
) -> str:
    """Load a whitelisted `.md` template and optionally substitute `{params}`."""
    directory = directory or _PROMPTS_DIR
    whitelist = whitelist or CHAT_TEMPLATE_NAMES
    path = _resolve_path(name, directory, whitelist)
    text = _read_template(str(path))
    if not params:
        return text
    # Only substitute known keys; unknown braces stay literal (safe for prose).
    return text.format_map(_FormatDict({k: str(v) for k, v in params.items()}))


def load_chat_prompt(name: str, **params: object) -> str:
    """Load a chat-pipeline template from `chat/prompts/`."""
    return load_prompt(name, params=params or None)


def clear_prompt_cache() -> None:
    """Drop cached template text (tests / hot-reload)."""
    _read_template.cache_clear()
