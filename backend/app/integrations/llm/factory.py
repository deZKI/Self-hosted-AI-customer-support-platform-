"""LLM provider factory — selects adapter from validated LLMConfig."""

from __future__ import annotations

import logging
from typing import Any, Mapping, Optional

from app.integrations.llm.base import BaseLLMService
from app.integrations.llm.exceptions import (
    APIKeyMissingError,
    InvalidLLMConfigError,
    UnknownProviderError,
)
from app.integrations.llm.mock import MockProvider
from app.integrations.llm.openai_compatible import (
    OpenAICompatibleProvider,
    OpenAINativeProvider,
)
from app.integrations.llm.presets import (
    get_preset,
    normalize_google_openai_base,
)
from app.integrations.llm.schemas import LLMConfig
from app.integrations.llm.url_safety import validate_llm_base_url
from app.integrations.llm.yandex import YandexProvider

logger = logging.getLogger(__name__)


def _folder_id_from_sources(
    *,
    folder_id: Optional[str],
    provider_config: Optional[Mapping[str, Any]],
    model: Optional[str],
) -> str:
    if folder_id and str(folder_id).strip():
        return str(folder_id).strip()
    if provider_config:
        for key in ("folder_id", "yandex_folder_id"):
            value = provider_config.get(key)
            if value and str(value).strip():
                return str(value).strip()
    if model and "://" in model:
        from app.integrations.llm.yandex import extract_folder_id_from_model

        extracted = extract_folder_id_from_model(model)
        if extracted:
            return extracted
    return ""


def llm_config_from_agent(
    agent: Any,
    *,
    api_key: Optional[str] = None,
    api_base: Optional[str] = None,
    model: Optional[str] = None,
    provider_type: Optional[str] = None,
    folder_id: Optional[str] = None,
    timeout: Optional[int] = None,
) -> LLMConfig:
    """Build LLMConfig from an Agent-like object without mutating it."""
    resolved_api_key = api_key if api_key is not None else getattr(agent, "api_key", None)
    resolved_api_base = api_base if api_base is not None else getattr(agent, "api_base", None)
    resolved_model = model if model is not None else getattr(agent, "model", None)
    raw_provider = (
        provider_type
        if provider_type is not None
        else getattr(agent, "provider_type", None)
    )
    # Non-string values (e.g. test doubles) must not become MagicMock reprs.
    resolved_provider = raw_provider if isinstance(raw_provider, str) and raw_provider else "openai"
    provider_config = getattr(agent, "provider_config", None) or {}
    if not isinstance(resolved_model, str):
        resolved_model = None
    if not isinstance(resolved_api_base, (str, type(None))):
        resolved_api_base = None
    resolved_folder = _folder_id_from_sources(
        folder_id=folder_id if isinstance(folder_id, str) else None,
        provider_config=provider_config if isinstance(provider_config, Mapping) else {},
        model=resolved_model if isinstance(resolved_model, str) else None,
    )
    temperature = float(getattr(agent, "temperature", 0.7) or 0.7)
    max_tokens = int(getattr(agent, "max_tokens", 2000) or 2000)

    extra: dict[str, Any] = {}
    if isinstance(provider_config, Mapping):
        extra.update(dict(provider_config))
    if resolved_folder:
        extra["folder_id"] = resolved_folder

    return LLMConfig(
        provider_type=str(resolved_provider),
        api_key=str(resolved_api_key or ""),
        model=str(resolved_model or ""),
        base_url=str(resolved_api_base) if resolved_api_base else None,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout or 30,
        extra=extra,
    )


def create_llm(config: LLMConfig, *, use_mock: bool = False) -> BaseLLMService:
    """Create a provider adapter from validated configuration."""
    if use_mock:
        logger.warning("Явно запрошен Mock LLM (только тесты/демо)")
        return MockProvider(model=config.model or "mock-model")

    if not config.api_key or not str(config.api_key).strip():
        raise APIKeyMissingError("api_key required")

    if not isinstance(config.provider_type, str):
        raise InvalidLLMConfigError("provider_type must be a string")

    provider_type = config.provider_type.strip()
    if not provider_type:
        raise InvalidLLMConfigError("provider_type is required")

    preset = get_preset(provider_type)
    if preset is None:
        raise UnknownProviderError(f"Unknown LLM provider_type: {provider_type}")

    model = (config.model or "").strip() or preset.default_model
    base_url = (config.base_url or "").strip() or None

    if provider_type == "google":
        base_url = normalize_google_openai_base(base_url)
    elif preset.pin_base_url:
        base_url = preset.default_base_url
    elif not base_url:
        base_url = preset.default_base_url

    if base_url:
        ok, reason = validate_llm_base_url(base_url)
        if not ok:
            raise InvalidLLMConfigError(reason)

    adapter = preset.adapter
    timeout = config.timeout

    if adapter == "yandex":
        folder_id = config.extra_str("folder_id")
        disable_logging = config.extra_bool("disable_logging", True)
        logger.info("Используется YandexProvider", extra={"event": "llm.provider.selected", "provider": "yandex"})
        return YandexProvider(
            api_key=config.api_key,
            folder_id=folder_id,
            model=model,
            base_url=base_url,
            timeout=timeout,
            disable_logging=disable_logging,
        )

    if adapter == "openai_native":
        logger.info("Используется OpenAINativeProvider", extra={"event": "llm.provider.selected", "provider": "openai_native"})
        return OpenAINativeProvider(
            api_key=config.api_key,
            model=model,
            timeout=timeout,
        )

    logger.info("Используется OpenAICompatibleProvider для %s", provider_type, extra={"event": "llm.provider.selected", "provider": provider_type})
    return OpenAICompatibleProvider(
        api_key=config.api_key,
        base_url=base_url or preset.default_base_url,
        model=model,
        timeout=timeout,
        send_stream_options=preset.send_stream_options,
        skip_temperature_for_reasoning=preset.skip_temperature_for_reasoning,
    )


def get_llm_service(
    agent=None,
    use_mock: bool = False,
    *,
    api_key: Optional[str] = None,
    api_base: Optional[str] = None,
    model: Optional[str] = None,
    provider_type: Optional[str] = None,
    folder_id: Optional[str] = None,
) -> BaseLLMService:
    """Compatibility factory used by chat/agents routers.

    Raises ValueError("api_key required") when production path lacks a key,
    matching the historical contract relied on by tests.
    """
    try:
        if agent is not None:
            config = llm_config_from_agent(
                agent,
                api_key=api_key,
                api_base=api_base,
                model=model,
                provider_type=provider_type,
                folder_id=folder_id,
            )
        else:
            resolved_provider = (
                provider_type
                if isinstance(provider_type, str) and provider_type.strip()
                else "openai"
            )
            preset = get_preset(resolved_provider)
            default_model = preset.default_model if preset else "gpt-6.1-sol"
            resolved_model = model if isinstance(model, str) else ""
            resolved_base = api_base if isinstance(api_base, str) else None
            extra = {}
            if isinstance(folder_id, str) and folder_id.strip():
                extra["folder_id"] = folder_id.strip()
            config = LLMConfig(
                provider_type=resolved_provider,
                api_key=api_key or "",
                model=resolved_model or default_model,
                base_url=resolved_base,
                extra=extra,
            )
        return create_llm(config, use_mock=use_mock)
    except APIKeyMissingError as error:
        raise ValueError("api_key required") from error
