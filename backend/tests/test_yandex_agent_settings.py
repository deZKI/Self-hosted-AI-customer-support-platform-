"""
API настроек агента: конфиг YandexGPT, шифрование, скрытие ключей.
"""

from __future__ import annotations

import pytest

from app.core import database
from app.core.encryption import decrypt_api_key
from app.modules.agents.exports import Agent


@pytest.mark.asyncio
async def test_update_agent_yandex_stores_folder_and_encrypts_key(
    client, default_agent_id
):
    response = await client.put(
        f"/api/v1/agent?agent_id={default_agent_id}",
        json={
            "provider_type": "yandex",
            "api_base": "https://ai.api.cloud.yandex.net/v1",
            "model": "yandexgpt/latest",
            "api_key": "yandex-secret-key-value",
            "temperature": 0.4,
            "max_tokens": 512,
            "provider_config": {"folder_id": "b1gtestfolder"},
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider_type"] == "yandex"
    assert body["api_base"] == "https://ai.api.cloud.yandex.net/v1"
    assert body["model"] == "yandexgpt/latest"
    assert body["max_tokens"] == 512
    assert body["provider_config"]["folder_id"] == "b1gtestfolder"
    assert body["api_key_set"] is True
    assert "yandex-secret-key-value" not in response.text
    assert body.get("api_key") is None

    async with database.AsyncSessionLocal() as session:
        agent = await session.get(Agent, default_agent_id)
        assert agent is not None
        assert agent.api_key != "yandex-secret-key-value"
        assert decrypt_api_key(agent.api_key) == "yandex-secret-key-value"


@pytest.mark.asyncio
async def test_update_agent_rejects_metadata_llm_base_url(client, default_agent_id):
    response = await client.put(
        f"/api/v1/agent?agent_id={default_agent_id}",
        json={"api_base": "http://169.254.169.254/"},
    )
    assert response.status_code == 400
    assert "not allowed" in response.json()["detail"].lower()


@pytest.mark.asyncio
async def test_model_change_does_not_clear_api_key(client, default_agent_id):
    first = await client.put(
        f"/api/v1/agent?agent_id={default_agent_id}",
        json={
            "provider_type": "yandex",
            "api_key": "keep-me-secret",
            "provider_config": {"folder_id": "folder-a"},
            "model": "yandexgpt/latest",
        },
    )
    assert first.status_code == 200
    second = await client.put(
        f"/api/v1/agent?agent_id={default_agent_id}",
        json={"model": "yandexgpt-lite/latest"},
    )
    assert second.status_code == 200
    assert second.json()["api_key_set"] is True
    assert second.json()["model"] == "yandexgpt-lite/latest"

    async with database.AsyncSessionLocal() as session:
        agent = await session.get(Agent, default_agent_id)
        assert decrypt_api_key(agent.api_key) == "keep-me-secret"
