"""`GET /api/v1/agent:kb-status` contract.

The endpoint is now *derived*: `kb_setup_completed` is true only when the agent has a
bound KB whose status is `active`. The legacy `Agent.kb_setup_completed` column is no
longer read anywhere, so an inconsistent flag can never influence the answer.
"""

import pytest
from sqlalchemy import select

import app.core.database as database
from app.modules.agents.models import Agent
from app.modules.knowledge.models import KnowledgeBase


async def _kb_status(client, agent_id: str) -> dict:
    response = await client.get(f"/api/v1/agent:kb-status?agent_id={agent_id}")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_bound_active_kb_is_completed(client, default_agent_id, bound_kb_id):
    payload = await _kb_status(client, default_agent_id)

    assert payload["agent_id"] == default_agent_id
    assert payload["kb_id"] == bound_kb_id
    assert payload["kb_setup_completed"] is True
    assert payload["kb"] is not None
    assert payload["kb"]["id"] == bound_kb_id
    assert payload["kb"]["embedding_provider"] == "jina"
    assert payload["kb"]["embedding_model"] == "jina-embeddings-v3"
    assert payload["kb"]["status"] == "active"


@pytest.mark.asyncio
async def test_unbound_agent_is_not_completed(client, default_agent_id):
    await client.put(
        f"/api/v1/agents/{default_agent_id}/knowledge-base", json={"kb_id": None}
    )

    payload = await _kb_status(client, default_agent_id)

    assert payload["kb_id"] is None
    assert payload["kb_setup_completed"] is False
    assert payload["kb"] is None


@pytest.mark.asyncio
async def test_errored_kb_is_not_completed(client, default_agent_id, bound_kb_id):
    async with database.AsyncSessionLocal() as session:
        kb = await session.get(KnowledgeBase, bound_kb_id)
        kb.status = "error"
        kb.error_message = "provider outage"
        await session.commit()

    payload = await _kb_status(client, default_agent_id)

    assert payload["kb_id"] == bound_kb_id, "The binding itself is untouched"
    assert payload["kb_setup_completed"] is False
    assert payload["kb"]["status"] == "error"


@pytest.mark.asyncio
async def test_resetting_kb_is_not_completed(client, default_agent_id, bound_kb_id):
    async with database.AsyncSessionLocal() as session:
        kb = await session.get(KnowledgeBase, bound_kb_id)
        kb.status = "resetting"
        await session.commit()

    payload = await _kb_status(client, default_agent_id)
    assert payload["kb_setup_completed"] is False


@pytest.mark.asyncio
async def test_unbound_agent_reports_setup_incomplete(client, default_agent_id):
    """Status is derived from the binding. An agent with no KB is not set up."""
    async with database.AsyncSessionLocal() as session:
        agent = await session.get(Agent, default_agent_id)
        agent.kb_id = None
        await session.commit()

    payload = await _kb_status(client, default_agent_id)
    assert payload["kb_id"] is None
    assert payload["kb_setup_completed"] is False
    assert payload["kb"] is None


@pytest.mark.asyncio
async def test_missing_kb_id_is_rejected(default_agent_id):
    """agents.kb_id is a foreign key. A missing knowledge base cannot be stored."""
    from sqlalchemy.exc import IntegrityError

    async with database.AsyncSessionLocal() as session:
        agent = await session.get(Agent, default_agent_id)
        agent.kb_id = "stale-kb-id"
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()


@pytest.mark.asyncio
async def test_deleting_kb_clears_the_agent_pointer(default_agent_id):
    """ON DELETE SET NULL clears the pointer, including one left on a soft-deleted agent."""
    from tests.conftest import make_test_kb

    async with database.AsyncSessionLocal() as session:
        agent = await session.get(Agent, default_agent_id)
        kb = make_test_kb(agent.workspace_id, "Disposable KB")
        session.add(kb)
        await session.flush()
        agent.kb_id = kb.id
        agent.deleted_at = agent.created_at
        await session.commit()
        kb_id = kb.id

    async with database.AsyncSessionLocal() as session:
        kb = await session.get(KnowledgeBase, kb_id)
        await session.delete(kb)
        await session.commit()

    async with database.AsyncSessionLocal() as session:
        agent = await session.get(Agent, default_agent_id)
        assert agent.kb_id is None


@pytest.mark.asyncio
async def test_kb_setup_endpoints_are_gone(client, default_agent_id):
    """The old setup/reset/jina routes must not exist any more."""
    for path in (
        "/api/v1/agent:kb-setup",
        "/api/v1/agent:kb-reset",
        "/api/v1/agent:jina-key",
        "/api/v1/agent:jina-key-status",
        "/api/v1/agent:test-jina-api",
        "/api/v1/agent:test-embedding-api",
    ):
        response = await client.post(f"{path}?agent_id={default_agent_id}", json={})
        assert response.status_code in (404, 405), (
            f"{path} should be removed, got {response.status_code}"
        )
