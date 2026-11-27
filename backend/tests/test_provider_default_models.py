"""Регрессия default model / base_url по веткам provider в get_llm_service.

Кейсы только конструируют provider, без сети:
- model из BaseLLMService.model;
- base_url из provider.client.base_url (AsyncOpenAI из openai SDK при создании
  не коннектится; httpx добавляет trailing slash — перед сравнением rstrip).

Покрывает таблицу обновления model ID (plan Lane B) и фиксирует баг:
фронт шлёт "moonshot" / "aliyun_bailian", раньше веток не было — оба
падали в else на api.openai.com.
"""

import pytest

from app.integrations.llm import (
    GOOGLE_OPENAI_BASE_URL,
    BaseLLMService,
    MockLLMService,
    OpenAIProvider,
    OpenAINativeProvider,
    get_llm_service,
)

API_KEY = "test-key"
OPENAI_COMPAT_BASE_URL = "https://api.openai.com/v1"

# provider_type -> (model по умолчанию, base_url по умолчанию)
EXPECTED_DEFAULTS = {
    "openai_native": ("gpt-6.1-sol", "https://api.openai.com/v1"),
    "google": ("gemini-3.8-flash", GOOGLE_OPENAI_BASE_URL),
    "anthropic": ("claude-sonnet-5-5", "https://api.anthropic.com/v1"),
    "xai": ("grok-4.7", "https://api.x.ai/v1"),
    "openrouter": ("openai/gpt-6.1-sol", "https://openrouter.ai/api/v1"),
    "zai": ("glm-5.3", "https://api.z.ai/v1"),
    "deepseek": ("deepseek-v4-flash", "https://api.deepseek.com/v1"),
    "volcengine": (
        "doubao-seed-2-1-pro-260628",
        "https://ark.cn-beijing.volces.com/api/v3",
    ),
    "tencentcloud": ("hy3", "https://api.hunyuan.cloud.tencent.com/v1"),
    "aliyun": ("qwen3.8-flash", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    "aliyun_bailian": (
        "qwen3.8-flash",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
    ),
    "moonshot": ("kimi-k3", "https://api.moonshot.cn/v1"),
    "siliconflow": ("deepseek-ai/DeepSeek-V4-Flash", "https://api.siliconflow.cn/v1"),
    "openai": ("gpt-6.1-sol", OPENAI_COMPAT_BASE_URL),
    "yandex": ("gpt://test-folder/yandexgpt/latest", "https://ai.api.cloud.yandex.net/v1"),
}

# Старые model ID больше не должны быть default ни в одной ветке
RETIRED_MODELS = [
    "gpt-4o",
    "openai/gpt-4o",
    "gemini-pro",
    "gemini-2.5-flash",
    "claude-3-5-sonnet-20241022",
    "grok-2-latest",
    "z1-preview",
    "doubao-pro-32k",
    "hunyuan-pro",
    "qwen-plus",
    "deepseek-ai/DeepSeek-V3",
]


def build(provider_type: str, **overrides) -> BaseLLMService:
    """Собрать service для provider (model=None → default ветки)."""
    kwargs = {"api_key": API_KEY, "model": None, "provider_type": provider_type}
    if provider_type == "yandex" and "folder_id" not in overrides:
        kwargs["folder_id"] = "test-folder"
    kwargs.update(overrides)
    return get_llm_service(**kwargs)


def base_url_of(service: BaseLLMService) -> str:
    """Фактический base_url провайдера (убираем trailing slash от httpx)."""
    return str(service.client.base_url).rstrip("/")


@pytest.mark.parametrize(
    ("provider_type", "expected_model", "expected_base_url"),
    [
        pytest.param(key, model, url, id=key)
        for key, (model, url) in EXPECTED_DEFAULTS.items()
    ],
)
def test_provider_default_model_and_base_url(provider_type, expected_model, expected_base_url):
    service = build(provider_type)

    assert isinstance(service, BaseLLMService)
    assert service.model == expected_model
    assert base_url_of(service) == expected_base_url


def test_deepseek_default_model_is_unchanged():
    """Единственная «неизменная» строка таблицы — зафиксировать отдельно."""
    service = build("deepseek")
    assert service.model == "deepseek-v4-flash"
    assert base_url_of(service) == "https://api.deepseek.com/v1"


def test_openai_native_uses_dedicated_provider_class():
    service = build("openai_native")

    assert isinstance(service, OpenAINativeProvider)
    assert service.model == "gpt-6.1-sol"
    assert base_url_of(service) == OpenAINativeProvider.OPENAI_BASE_URL


def test_google_uses_openai_compatible_surface_without_stream_options():
    service = build("google")

    assert isinstance(service, OpenAIProvider)
    assert service.send_stream_options is False
    assert base_url_of(service) == GOOGLE_OPENAI_BASE_URL
    assert service.model == "gemini-3.8-flash"


@pytest.mark.parametrize("provider_type", ["moonshot", "aliyun_bailian"])
def test_frontend_provider_types_no_longer_fall_through_to_openai(provider_type):
    """Баг: moonshot/aliyun_bailian с фронта раньше падали в else → api.openai.com."""
    service = build(provider_type)

    assert isinstance(service, OpenAIProvider)
    assert "api.openai.com" not in base_url_of(service)
    assert base_url_of(service) == EXPECTED_DEFAULTS[provider_type][1]
    assert service.model == EXPECTED_DEFAULTS[provider_type][0]


def test_aliyun_bailian_matches_legacy_aliyun_branch():
    """Совместимость: ключи aliyun и aliyun_bailian → один и тот же service."""
    legacy = build("aliyun")
    frontend = build("aliyun_bailian")

    assert base_url_of(legacy) == base_url_of(frontend)
    assert legacy.model == frontend.model == "qwen3.8-flash"


def test_tencentcloud_branch_is_kept():
    service = build("tencentcloud")

    assert isinstance(service, OpenAIProvider)
    assert base_url_of(service) == "https://api.hunyuan.cloud.tencent.com/v1"
    assert service.model == "hy3"


@pytest.mark.parametrize("retired", RETIRED_MODELS)
def test_retired_model_ids_are_not_factory_defaults(retired):
    """После обновления default ветки не должны содержать старые model ID."""
    defaults = [model for model, _ in EXPECTED_DEFAULTS.values()]
    assert retired not in defaults


def test_unknown_provider_type_raises():
    """Неизвестный provider_type не должен тихо падать на OpenAI."""
    from app.integrations.llm.exceptions import UnknownProviderError

    with pytest.raises(UnknownProviderError):
        build("some_totally_unknown_provider")


@pytest.mark.parametrize(
    "provider_type",
    sorted(set(EXPECTED_DEFAULTS) - {"openai_native", "yandex"}),
)
def test_explicit_model_and_api_base_override_defaults(provider_type):
    """Явные model/api_base пользователя не меняются при смене default."""
    service = build(
        provider_type,
        model="user-chosen-model",
        api_base="https://proxy.example.com/v1",
    )

    assert service.model == "user-chosen-model"
    assert base_url_of(service) == "https://proxy.example.com/v1"


def test_yandex_explicit_model_and_base_url_override():
    service = build(
        "yandex",
        model="yandexgpt-lite/latest",
        api_base="https://proxy.example.com/v1",
    )
    assert service.model == "gpt://test-folder/yandexgpt-lite/latest"
    assert base_url_of(service) == "https://proxy.example.com/v1"


def test_openai_native_pins_the_official_base_url():
    """openai_native — фиксированный base_url (как задумано); api_base не применяется."""
    service = build(
        "openai_native",
        model="user-chosen-model",
        api_base="https://proxy.example.com/v1",
    )

    assert service.model == "user-chosen-model"
    assert base_url_of(service) == OpenAINativeProvider.OPENAI_BASE_URL


@pytest.mark.parametrize("provider_type", ["openai", "moonshot", "aliyun_bailian"])
def test_empty_model_string_falls_back_to_default(provider_type):
    """Пустой model в Agent (как в сиде) → default ветки."""
    service = build(provider_type, model="")

    assert service.model == EXPECTED_DEFAULTS[provider_type][0]


def test_missing_api_key_raises_instead_of_returning_mock():
    """The production path must never fall through to Mock (issue #19).

    Wave 1 changed `get_llm_service` so that ``use_mock=False`` + no key raises
    ``ValueError("api_key required")``. This file used to pin the old silent
    Mock fallback and was deliberately left RED for the api-surface lane.
    """
    with pytest.raises(ValueError, match="api_key required"):
        get_llm_service(api_key="", model=None, provider_type="moonshot")


def test_explicit_mock_still_returns_mock_service():
    """`use_mock=True` — единственный способ получить Mock."""
    service = get_llm_service(
        use_mock=True, api_key="", model=None, provider_type="moonshot"
    )

    assert isinstance(service, MockLLMService)


def test_every_provider_the_database_can_store_has_its_own_branch():
    """Ни один provider_type из enum не должен случайно попасть на api.openai.com."""
    from app.modules.agents.exports import Agent

    stored_providers = Agent.provider_type.type.enums
    openai_compatible_keys = {"openai", "openai_native"}

    for provider_type in stored_providers:
        if provider_type in openai_compatible_keys:
            continue
        service = build(provider_type)
        assert base_url_of(service) != OPENAI_COMPAT_BASE_URL, (
            f"{provider_type} 落到了 else 分支（api.openai.com）"
        )
        assert provider_type in EXPECTED_DEFAULTS, f"{provider_type} 缺少默认值断言"


def test_yandex_provider_uses_ai_studio_base_and_folder():
    from app.integrations.llm import YandexProvider

    service = build("yandex")
    assert isinstance(service, YandexProvider)
    assert service.folder_id == "test-folder"
    assert service.model == "gpt://test-folder/yandexgpt/latest"
    assert base_url_of(service) == "https://ai.api.cloud.yandex.net/v1"
