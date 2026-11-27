"""Shared LLM provider interface and usage helpers."""

from __future__ import annotations

import asyncio
import logging
import random
from abc import ABC, abstractmethod
from typing import Any, AsyncGenerator, Awaitable, Callable, Dict, List, Optional, TypeVar

from app.core.config import settings
from app.integrations.llm.exceptions import (
    ProviderRateLimitedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    classify_llm_error,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")


class BaseLLMService(ABC):
    """LLM service abstract base class."""

    def __init__(self, model: str, timeout: int = 30):
        self.model = model
        self.timeout = timeout
        self.last_usage: Optional[Dict[str, int]] = None
        logger.info(
            "Инициализирован %s: model=%s, timeout=%sс",
            self.__class__.__name__,
            model,
            timeout,
            extra={"event": "llm.provider.initialized", "model": model, "provider": self.__class__.__name__},
        )

    def reset_last_usage(self) -> None:
        self.last_usage = None

    def set_last_usage(self, usage: Optional[object]) -> None:
        if not usage:
            logger.debug("set_last_usage: usage пуст, кэш очищен")
            self.last_usage = None
            return

        prompt_tokens = getattr(usage, "prompt_tokens", None)
        completion_tokens = getattr(usage, "completion_tokens", None)
        total_tokens = getattr(usage, "total_tokens", None)

        if isinstance(usage, dict):
            prompt_tokens = usage.get("prompt_tokens", prompt_tokens)
            completion_tokens = usage.get("completion_tokens", completion_tokens)
            total_tokens = usage.get("total_tokens", total_tokens)

        logger.debug(
            "set_last_usage: тип=%s prompt=%r completion=%r total=%r",
            type(usage).__name__,
            prompt_tokens,
            completion_tokens,
            total_tokens,
        )

        # Only cache confirmed provider usage — never invent zeros.
        if all(isinstance(value, int) for value in (prompt_tokens, completion_tokens, total_tokens)):
            self.last_usage = {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            }
            logger.debug("set_last_usage: закэширован usage провайдера=%s", self.last_usage)
        else:
            logger.warning("set_last_usage: пропущено — не все значения int")
            self.last_usage = None

    def get_last_usage(self) -> Optional[Dict[str, int]]:
        return self.last_usage

    @abstractmethod
    async def chat_completion(
        self,
        messages: List[Dict[str, str]],
        system_prompt: Optional[str] = None,
        stream: bool = True,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> AsyncGenerator[str, None]:
        """Yield response fragments (stream) or a single full message."""

    @abstractmethod
    async def test_connection(self) -> bool:
        """Return True when the provider accepts a minimal request."""


def skips_openai_temperature(model: str) -> bool:
    """Return whether an OpenAI native model rejects temperature overrides."""
    return model.lower().startswith(("o1", "o3", "o4"))


async def retry_llm_operation(
    operation_name: str,
    operation: Callable[[], Awaitable[T]],
) -> T:
    """Retry only transient provider failures with exponential backoff + jitter."""
    last_error: Optional[Exception] = None

    for attempt in range(1, settings.llm_retry_attempts + 1):
        try:
            return await operation()
        except Exception as error:
            classified = classify_llm_error(error)
            if not isinstance(
                classified,
                (ProviderRateLimitedError, ProviderUnavailableError, ProviderTimeoutError),
            ):
                raise classified from error
            last_error = classified
            if attempt >= settings.llm_retry_attempts:
                raise classified from error

            delay_cap = min(
                settings.llm_retry_max_delay_seconds,
                settings.llm_retry_base_delay_seconds * (2 ** (attempt - 1)),
            )
            delay = delay_cap + random.uniform(0, max(delay_cap * 0.1, 0.1))
            logger.warning(
                "%s не удался с %s на попытке %s/%s, повтор через %.2fs",
                operation_name,
                classified.code,
                attempt,
                settings.llm_retry_attempts,
                delay,
                extra={"event": "llm.retry", "attempt": attempt, "error_code": classified.code},
            )
            await asyncio.sleep(delay)

    if last_error:
        raise last_error
    raise ProviderUnavailableError(f"{operation_name} failed without an error")


async def run_with_timeout(awaitable: Awaitable[T], timeout_seconds: int) -> T:
    try:
        return await asyncio.wait_for(awaitable, timeout=timeout_seconds)
    except asyncio.TimeoutError as error:
        raise ProviderTimeoutError(
            f"LLM request timed out after {timeout_seconds}s"
        ) from error


def build_openai_http_client(*, timeout: int) -> Any:
    """httpx client that refuses redirects (Authorization must not leak)."""
    import httpx

    return httpx.AsyncClient(timeout=timeout, follow_redirects=False)


__all__ = [
    "BaseLLMService",
    "build_openai_http_client",
    "retry_llm_operation",
    "run_with_timeout",
    "skips_openai_temperature",
]
