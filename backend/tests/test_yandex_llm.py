"""Тесты YandexProvider и фабрики (HTTP-заглушки, без реальных API-ключей)."""

from __future__ import annotations

import sys
import types

import pytest

from app.integrations.llm import (
    InvalidLLMConfigError,
    LLMConfig,
    YandexProvider,
    create_llm,
    get_llm_service,
)
from app.integrations.llm.url_safety import validate_llm_base_url
from app.integrations.llm.yandex import resolve_yandex_model


class _FakeStreamResponse:
    def __init__(self, chunks):
        self._chunks = iter(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self._chunks)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


class _FakeCompletions:
    def __init__(self):
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        usage = types.SimpleNamespace(
            prompt_tokens=3, completion_tokens=5, total_tokens=8
        )
        delta = types.SimpleNamespace(content="привет")
        choice = types.SimpleNamespace(delta=delta)
        chunk = types.SimpleNamespace(choices=[choice], usage=usage)
        return _FakeStreamResponse([chunk])


class _RecordingAsyncOpenAI:
    last_kwargs = None

    def __init__(self, *args, **kwargs):
        _RecordingAsyncOpenAI.last_kwargs = kwargs
        self.chat = types.SimpleNamespace(completions=_FakeCompletions())


@pytest.fixture
def fake_openai(monkeypatch):
    monkeypatch.setitem(
        sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=_RecordingAsyncOpenAI)
    )
    _RecordingAsyncOpenAI.last_kwargs = None
    return _RecordingAsyncOpenAI


def test_resolve_yandex_model_expands_short_name():
    assert (
        resolve_yandex_model("yandexgpt/latest", "b1gfolder")
        == "gpt://b1gfolder/yandexgpt/latest"
    )
    assert resolve_yandex_model("yandexgpt", "b1gfolder") == "gpt://b1gfolder/yandexgpt/latest"
    assert (
        resolve_yandex_model("gpt://other/yandexgpt/latest", "b1gfolder")
        == "gpt://other/yandexgpt/latest"
    )


def test_yandex_requires_folder_id(fake_openai):
    with pytest.raises(InvalidLLMConfigError):
        YandexProvider(api_key="key", folder_id="", model="yandexgpt/latest")


def test_yandex_client_headers_and_project(fake_openai):
    provider = YandexProvider(
        api_key="secret-key",
        folder_id="b1gfolder",
        model="yandexgpt/latest",
    )
    kwargs = fake_openai.last_kwargs
    assert kwargs["api_key"] == "secret-key"
    assert kwargs["project"] == "b1gfolder"
    assert kwargs["base_url"].rstrip("/") == "https://ai.api.cloud.yandex.net/v1"
    assert kwargs["default_headers"]["x-folder-id"] == "b1gfolder"
    assert kwargs["default_headers"]["x-data-logging-enabled"] == "false"
    assert provider.model == "gpt://b1gfolder/yandexgpt/latest"


@pytest.mark.asyncio
async def test_yandex_streaming_and_usage(fake_openai):
    provider = YandexProvider(
        api_key="secret-key",
        folder_id="b1gfolder",
        model="yandexgpt/latest",
    )
    chunks = []
    async for part in provider.chat_completion(
        messages=[{"role": "user", "content": "hi"}],
        stream=True,
    ):
        chunks.append(part)

    assert chunks == ["привет"]
    assert provider.get_last_usage() == {
        "prompt_tokens": 3,
        "completion_tokens": 5,
        "total_tokens": 8,
    }
    call = provider.client.chat.completions.calls[0]
    assert call["model"] == "gpt://b1gfolder/yandexgpt/latest"
    assert call["stream"] is True


def test_create_llm_yandex_from_config(fake_openai):
    config = LLMConfig(
        provider_type="yandex",
        api_key="k",
        model="yandexgpt-lite/latest",
        extra={"folder_id": "folder-1"},
    )
    llm = create_llm(config)
    assert isinstance(llm, YandexProvider)
    assert llm.folder_id == "folder-1"
    assert llm.model == "gpt://folder-1/yandexgpt-lite/latest"


def test_get_llm_service_reads_folder_from_provider_config(fake_openai):
    agent = types.SimpleNamespace(
        api_key="k",
        api_base=None,
        model="yandexgpt/latest",
        provider_type="yandex",
        provider_config={"folder_id": "from-config"},
        temperature=0.5,
        max_tokens=512,
    )
    llm = get_llm_service(agent)
    assert isinstance(llm, YandexProvider)
    assert llm.folder_id == "from-config"


def test_validate_llm_base_url_blocks_metadata():
    ok, reason = validate_llm_base_url("http://169.254.169.254/latest/meta-data")
    assert ok is False
    assert "metadata" in reason.lower() or "not allowed" in reason.lower()


def test_validate_llm_base_url_blocks_localhost_by_default():
    ok, reason = validate_llm_base_url("http://localhost:11434/v1")
    assert ok is False
    assert "trusted" in reason.lower() or "localhost" in reason.lower()


def test_validate_llm_base_url_allows_trusted_local(monkeypatch):
    import app.integrations.llm.url_safety as url_safety

    monkeypatch.setattr(
        url_safety.settings,
        "llm_trusted_base_url_hosts",
        "localhost,host.docker.internal",
    )
    ok, reason = validate_llm_base_url("http://localhost:11434/v1")
    assert ok is True
    assert reason == ""


@pytest.mark.asyncio
async def test_yandex_aclose_releases_http_client(fake_openai, monkeypatch):
    closed = {"client": False, "http": False}

    class _Http:
        async def aclose(self):
            closed["http"] = True

    class _Client(_RecordingAsyncOpenAI):
        async def close(self):
            closed["client"] = True

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=_Client))
    http = _Http()
    provider = YandexProvider(
        api_key="k",
        folder_id="f",
        model="yandexgpt/latest",
        http_client=http,
    )
    # We passed http_client so provider does not own it — still close client.
    provider._owns_http_client = True
    await provider.aclose()
    assert closed["client"] is True
    assert closed["http"] is True
