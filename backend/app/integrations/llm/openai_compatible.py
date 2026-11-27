"""Универсальный адаптер OpenAI-compatible chat completions."""

from __future__ import annotations

import asyncio
import logging

from app.core.logging import safe_error_message
from typing import Any, AsyncGenerator, Dict, List, Optional

from app.core.config import settings
from app.integrations.llm.base import (
    BaseLLMService,
    build_openai_http_client,
    retry_llm_operation,
    run_with_timeout,
    skips_openai_temperature,
)
from app.integrations.llm.exceptions import LLMError, classify_llm_error
from app.integrations.llm.presets import OPENAI_NATIVE_BASE_URL

logger = logging.getLogger(__name__)


class OpenAICompatibleProvider(BaseLLMService):
    """HTTP-клиент для любой OpenAI-compatible поверхности /v1/chat/completions."""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-3.5-turbo",
        timeout: int = 30,
        *,
        send_stream_options: bool = True,
        skip_temperature_for_reasoning: bool = False,
        default_headers: Optional[Dict[str, str]] = None,
        project: Optional[str] = None,
        http_client: Any = None,
    ):
        super().__init__(model=model, timeout=timeout)
        from openai import AsyncOpenAI

        self.send_stream_options = send_stream_options
        self.skip_temperature_for_reasoning = skip_temperature_for_reasoning
        self._owns_http_client = http_client is None
        self._http_client = http_client or build_openai_http_client(timeout=timeout)

        client_kwargs: Dict[str, Any] = {
            "api_key": api_key,
            "base_url": base_url,
            "timeout": timeout,
            "http_client": self._http_client,
        }
        if default_headers:
            client_kwargs["default_headers"] = default_headers
        if project:
            client_kwargs["project"] = project

        self.client = AsyncOpenAI(**client_kwargs)

    async def aclose(self) -> None:
        """Освободить HTTP-клиент, если создавали сами."""
        close = getattr(self.client, "close", None)
        if callable(close):
            result = close()
            if asyncio.iscoroutine(result):
                await result
        if self._owns_http_client and self._http_client is not None:
            await self._http_client.aclose()

    def _build_request_params(
        self,
        messages: List[Dict[str, str]],
        *,
        stream: bool,
        temperature: Optional[float],
        max_tokens: Optional[int],
    ) -> Dict[str, Any]:
        request_params: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "max_tokens": 2000 if max_tokens is None else max_tokens,
        }
        skip_temp = self.skip_temperature_for_reasoning and skips_openai_temperature(
            self.model
        )
        if not skip_temp:
            request_params["temperature"] = 0.7 if temperature is None else temperature
        if stream and self.send_stream_options:
            request_params["stream_options"] = {"include_usage": True}
        return request_params

    async def chat_completion(
        self,
        messages: List[Dict[str, str]],
        system_prompt: Optional[str] = None,
        stream: bool = True,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> AsyncGenerator[str, None]:
        try:
            if system_prompt:
                messages = [{"role": "system", "content": system_prompt}] + messages

            self.reset_last_usage()
            request_params = self._build_request_params(
                messages,
                stream=stream,
                temperature=temperature,
                max_tokens=max_tokens,
            )

            logger.info(
                "openai-compatible chat-запрос model=%s stream=%s temperature=%r max_tokens=%r",
                self.model,
                stream,
                request_params.get("temperature"),
                request_params["max_tokens"],
            )

            async def create_response():
                return await self.client.chat.completions.create(**request_params)

            response = await retry_llm_operation(
                "openai-compatible chat request",
                create_response,
            )

            if stream:
                async for chunk in response:
                    if getattr(chunk, "usage", None):
                        self.set_last_usage(chunk.usage)
                    if chunk.choices and chunk.choices[0].delta.content:
                        yield chunk.choices[0].delta.content
                        await asyncio.sleep(0)
            else:
                self.set_last_usage(getattr(response, "usage", None))
                if response.choices:
                    yield response.choices[0].message.content

        except LLMError:
            raise
        except Exception as error:
            logger.error("Вызов OpenAI-compatible API не удался: %s", safe_error_message(error))
            raise classify_llm_error(error) from error

    async def test_connection(self) -> bool:
        try:
            await run_with_timeout(
                self.client.chat.completions.create(
                    model=self.model,
                    messages=[{"role": "user", "content": "Hello"}],
                    max_tokens=5,
                ),
                settings.llm_test_timeout_seconds,
            )
            return True
        except Exception as error:
            classified = classify_llm_error(error)
            logger.error(
                "Тест соединения OpenAI-compatible не удался [%s]: %s",
                classified.code,
                safe_error_message(error),
                extra={"event": "llm.connection_test.failed", "error_code": classified.code, "model": self.model},
            )
            return False

    @staticmethod
    async def list_models(
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        model_prefixes: tuple[str, ...] = ("gpt-", "o1", "o3", "o4", "chatgpt-"),
    ) -> List[str]:
        from openai import AsyncOpenAI

        http_client = build_openai_http_client(timeout=settings.llm_test_timeout_seconds)
        client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            http_client=http_client,
        )
        try:
            models = await client.models.list()
            chat_models = [
                m.id
                for m in models.data
                if any(m.id.startswith(prefix) for prefix in model_prefixes)
            ]
            return sorted(chat_models, reverse=True)
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                result = close()
                if asyncio.iscoroutine(result):
                    await result
            await http_client.aclose()


class OpenAINativeProvider(OpenAICompatibleProvider):
    """Официальный API OpenAI: фиксированный base URL и правила temperature для reasoning-моделей."""

    OPENAI_BASE_URL = OPENAI_NATIVE_BASE_URL

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o",
        timeout: int = 30,
        **kwargs: Any,
    ):
        super().__init__(
            api_key=api_key,
            base_url=self.OPENAI_BASE_URL,
            model=model,
            timeout=timeout,
            send_stream_options=True,
            skip_temperature_for_reasoning=True,
            **kwargs,
        )


# Backwards-compatible name used by existing tests and call sites.
OpenAIProvider = OpenAICompatibleProvider
