"""Typed LLM provider configuration (never pass ORM Agent into HTTP clients)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional


@dataclass(frozen=True)
class LLMConfig:
    """Validated settings for creating an LLM provider adapter."""

    provider_type: str
    api_key: str
    model: str
    base_url: Optional[str] = None
    temperature: float = 0.7
    max_tokens: int = 2000
    timeout: int = 30
    # Provider-specific knobs (folder_id, send_stream_options, skip_temperature, …)
    extra: Mapping[str, Any] = field(default_factory=dict)

    def extra_str(self, key: str, default: str = "") -> str:
        value = self.extra.get(key, default)
        return str(value) if value is not None else default

    def extra_bool(self, key: str, default: bool = False) -> bool:
        value = self.extra.get(key, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value) if value is not None else default
