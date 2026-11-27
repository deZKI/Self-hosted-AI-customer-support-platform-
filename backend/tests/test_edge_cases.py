"""
Набор edge-case тестов.
Граничные условия, нестандартные входы и сценарии ошибок.
"""

import pytest
import asyncio
import json


class TestEdgeCases:
    """Набор тестов граничных условий и краевых случаев."""

    @pytest.mark.asyncio
    async def test_empty_message_handling(self, client):
        """Обработка пустых сообщений и сообщений из одних пробелов"""
        response = await client.get("/api/v1/agent:default")
        agent_id = response.json()["id"]

        # Empty message should fail validation
        response = await client.post(
            "/api/v1/chat",
            json={
                "agent_id": agent_id,
                "message": "",
            },
        )
        # Ошибка валидации or success (some systems might handle empty gracefully)
        assert response.status_code in [200, 422]

        # Whitespace-only message should also be handled
        response = await client.post(
            "/api/v1/chat",
            json={
                "agent_id": agent_id,
                "message": "   ",
            },
        )
        assert response.status_code in [200, 422]

    @pytest.mark.asyncio
    async def test_maximum_length_message(self, client):
        """Обработка сообщений максимальной длины"""
        response = await client.get("/api/v1/agent:default")
        agent_id = response.json()["id"]

        # Test exactly at the limit (1000 characters)
        max_message = "A" * 1000
        response = await client.post(
            "/api/v1/chat",
            json={
                "agent_id": agent_id,
                "message": max_message,
            },
        )
        assert response.status_code == 200
    @pytest.mark.asyncio
    async def test_quota_boundary_conditions(self, client):
        """Квота на граничных значениях"""
        response = await client.get("/api/v1/agent:default")
        agent_id = response.json()["id"]

        # Получить информацию о квоте
        response = await client.get(f"/api/v1/quota?agent_id={agent_id}")
        assert response.status_code == 200
        quota = response.json()

        # Verify quota values are reasonable. #62 retired the daily message
        # counter: the four storage/abuse guards are all that remain.
        assert quota["max_urls"] > 0
        assert quota["max_files"] > 0
        assert quota["used_urls"] >= 0
        assert quota["used_files"] >= 0
        assert quota["remaining_urls"] >= 0
        assert quota["remaining_files"] >= 0
        for retired in (
            "max_messages_per_day",
            "used_messages_today",
            "remaining_messages_today",
        ):
            assert retired not in quota, f"{retired} must be gone"

        # Verify consistency
        assert quota["used_urls"] <= quota["max_urls"]
        assert quota["used_files"] <= quota["max_files"]

    @pytest.mark.asyncio
    async def test_session_id_variations(self, client):
        """Разные форматы session_id"""
        response = await client.get("/api/v1/agent:default")
        agent_id = response.json()["id"]

        # Test different session ID formats
        session_ids = [
            "simple_session",
            "session-with-dashes",
            "session_with_underscores",
            "session.with.dots",
            "SESSION_WITH_CAPS",
            "session123",
            "123456",
            "",  # Empty session ID
            None,  # No session ID provided
        ]

        for session_id in session_ids:
            response = await client.post(
                "/api/v1/chat",
                json={
                    "agent_id": agent_id,
                    "message": f"Test message for {session_id}",
                    "session_id": session_id if session_id else None,
                },
            )
            # All should be handled gracefully
            assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_agent_config_boundary_values(self, client):
        """Конфигурация агента на граничных значениях"""
        response = await client.get("/api/v1/agent:default")
        original_config = response.json()
        agent_id = original_config["id"]

        try:
            # Test minimum values
            response = await client.put(
                f"/api/v1/agent?agent_id={agent_id}",
                json={
                    "temperature": 0.0,
                    "top_k": 1,
                }
            )
            assert response.status_code == 200

            # Test maximum values
            response = await client.put(
                f"/api/v1/agent?agent_id={agent_id}",
                json={
                    "temperature": 2.0,
                    "top_k": 20,
                }
            )
            assert response.status_code == 200

            # Test invalid values (should fail)
            response = await client.put(
                f"/api/v1/agent?agent_id={agent_id}",
                json={
                    "temperature": 3.0,  # Too high
                }
            )
            assert response.status_code == 422  # Ошибка валидации

        finally:
            restore_payload = {
                "temperature": original_config["temperature"],
                "top_k": original_config["top_k"],
            }

            await client.put(
                f"/api/v1/agent?agent_id={agent_id}",
                json=restore_payload,
            )

    @pytest.mark.asyncio
    async def test_delete_nonexistent_items(self, client, bound_kb_id):
        """Удаление несуществующих объектов"""
        response = await client.delete(
            f"/api/v1/knowledge-bases/{bound_kb_id}/files:delete?file_id=kf_nonexistent123"
        )
        assert response.status_code == 404

        response = await client.delete(
            f"/api/v1/knowledge-bases/{bound_kb_id}/urls:delete?url_id=99999"
        )
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_very_long_session_id(self, client):
        """Необычно длинный session_id"""
        response = await client.get("/api/v1/agent:default")
        agent_id = response.json()["id"]

        # Very long session ID (500 characters)
        long_session_id = "a" * 500

        response = await client.post(
            "/api/v1/chat",
            json={
                "agent_id": agent_id,
                "message": "Test",
                "session_id": long_session_id,
            },
        )
        # Должно обрабатываться без сбоя (may accept or reject based on validation)
        assert response.status_code in [200, 422]
    @pytest.mark.asyncio
    async def test_concurrent_quota_checks(self, client):
        """Параллельная проверка квоты не ломает поведение"""
        response = await client.get("/api/v1/agent:default")
        agent_id = response.json()["id"]

        # Send many concurrent quota read requests (the retired `check_quota`
        # spent a row lock here; reading the quota needs none).
        async def read_quota():
            return await client.get(f"/api/v1/quota?agent_id={agent_id}")

        tasks = [read_quota() for _ in range(20)]
        results = await asyncio.gather(*tasks)

        # Все должны завершиться успешно
        successful = sum(1 for r in results if r.status_code == 200)
        assert successful == 20

        # Все должны вернуть согласованные данные
        quotas = [r.json() for r in results]
        first_quota = quotas[0]
        for quota in quotas[1:]:
            assert quota["max_urls"] == first_quota["max_urls"]
            assert quota["max_files"] == first_quota["max_files"]

