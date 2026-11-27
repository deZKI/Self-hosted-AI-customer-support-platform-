"""Configuration presets for known OpenAI-compatible providers.

Differences between these providers are only base URL, default model and a few
flags — they all share OpenAICompatibleProvider.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional


GOOGLE_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
YANDEX_DEFAULT_BASE_URL = "https://ai.api.cloud.yandex.net/v1"
YANDEX_DEFAULT_MODEL = "yandexgpt/latest"
OPENAI_NATIVE_BASE_URL = "https://api.openai.com/v1"


@dataclass(frozen=True)
class ProviderPreset:
    default_base_url: str
    default_model: str
    send_stream_options: bool = True
    skip_temperature_for_reasoning: bool = False
    pin_base_url: bool = False
    # Adapter kind selected by the factory.
    adapter: str = "openai_compatible"  # openai_compatible | openai_native | yandex


PROVIDER_PRESETS: Dict[str, ProviderPreset] = {
    "openai": ProviderPreset(
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-6.1-sol",
    ),
    "openai_native": ProviderPreset(
        default_base_url=OPENAI_NATIVE_BASE_URL,
        default_model="gpt-6.1-sol",
        pin_base_url=True,
        skip_temperature_for_reasoning=True,
        adapter="openai_native",
    ),
    "google": ProviderPreset(
        default_base_url=GOOGLE_OPENAI_BASE_URL,
        default_model="gemini-3.8-flash",
        send_stream_options=False,
    ),
    "anthropic": ProviderPreset(
        default_base_url="https://api.anthropic.com/v1",
        default_model="claude-sonnet-5-5",
    ),
    "xai": ProviderPreset(
        default_base_url="https://api.x.ai/v1",
        default_model="grok-4.7",
    ),
    "openrouter": ProviderPreset(
        default_base_url="https://openrouter.ai/api/v1",
        default_model="openai/gpt-6.1-sol",
    ),
    "zai": ProviderPreset(
        default_base_url="https://api.z.ai/v1",
        default_model="glm-5.3",
    ),
    "deepseek": ProviderPreset(
        default_base_url="https://api.deepseek.com/v1",
        default_model="deepseek-v4-flash",
    ),
    "volcengine": ProviderPreset(
        default_base_url="https://ark.cn-beijing.volces.com/api/v3",
        default_model="doubao-seed-2-1-pro-260628",
    ),
    "moonshot": ProviderPreset(
        default_base_url="https://api.moonshot.cn/v1",
        default_model="kimi-k3",
    ),
    "aliyun": ProviderPreset(
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen3.8-flash",
    ),
    "aliyun_bailian": ProviderPreset(
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen3.8-flash",
    ),
    "tencentcloud": ProviderPreset(
        default_base_url="https://api.hunyuan.cloud.tencent.com/v1",
        default_model="hy3",
    ),
    "siliconflow": ProviderPreset(
        default_base_url="https://api.siliconflow.cn/v1",
        default_model="deepseek-ai/DeepSeek-V4-Flash",
    ),
    "yandex": ProviderPreset(
        default_base_url=YANDEX_DEFAULT_BASE_URL,
        default_model=YANDEX_DEFAULT_MODEL,
        adapter="yandex",
    ),
}


def normalize_google_openai_base(api_base: Optional[str]) -> str:
    """Normalise a user-supplied Google API base to the OpenAI-compatible surface."""
    if not api_base:
        return GOOGLE_OPENAI_BASE_URL

    normalised = api_base.rstrip("/")
    if normalised.endswith("/openai"):
        return normalised
    if normalised.endswith("/v1beta"):
        return f"{normalised}/openai"
    return normalised


def get_preset(provider_type: str) -> Optional[ProviderPreset]:
    return PROVIDER_PRESETS.get(provider_type)
