"""LLM integration package — OpenAI-compatible providers + YandexGPT + Mock."""

from app.integrations.llm.base import BaseLLMService, skips_openai_temperature
from app.integrations.llm.exceptions import (
    APIKeyInvalidError,
    APIKeyMissingError,
    InvalidLLMConfigError,
    LLMError,
    ModelNotFoundError,
    ProviderPermissionError,
    ProviderRateLimitedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    UnknownProviderError,
    classify_llm_error,
)
from app.integrations.llm.factory import create_llm, get_llm_service, llm_config_from_agent
from app.integrations.llm.mock import MockLLMService, MockProvider
from app.integrations.llm.openai_compatible import (
    OpenAICompatibleProvider,
    OpenAINativeProvider,
    OpenAIProvider,
)
from app.integrations.llm.presets import GOOGLE_OPENAI_BASE_URL, YANDEX_DEFAULT_BASE_URL
from app.integrations.llm.schemas import LLMConfig
from app.integrations.llm.yandex import YandexProvider

__all__ = [
    "APIKeyInvalidError",
    "APIKeyMissingError",
    "BaseLLMService",
    "GOOGLE_OPENAI_BASE_URL",
    "InvalidLLMConfigError",
    "LLMConfig",
    "LLMError",
    "MockLLMService",
    "MockProvider",
    "ModelNotFoundError",
    "OpenAICompatibleProvider",
    "OpenAINativeProvider",
    "OpenAIProvider",
    "ProviderPermissionError",
    "ProviderRateLimitedError",
    "ProviderTimeoutError",
    "ProviderUnavailableError",
    "UnknownProviderError",
    "YANDEX_DEFAULT_BASE_URL",
    "YandexProvider",
    "classify_llm_error",
    "create_llm",
    "get_llm_service",
    "llm_config_from_agent",
    "skips_openai_temperature",
]
