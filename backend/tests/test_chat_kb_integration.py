"""Интеграция: chat после индексации KB.

Поток: kb_id → документы в Qdrant → retrieval → KB-контекст в ответе.
После decoupling scope = kb_id: нет tenant в retrieve и в payload Qdrant.
Проверки: `search_kb` и что chat передаёт в `KbRetrievalService.retrieve`.
"""


import pytest
from unittest.mock import AsyncMock, MagicMock, patch

import app.core.database as database
from app.modules.agents.models import Agent
from app.modules.knowledge.models import KbDocument
from app.modules.workspaces.models import (
    Workspace,
    WorkspaceQuota,
)
from app.core.encryption import encrypt_api_key
from app.modules.knowledge.exports.services import KbRetrievalService
from app.modules.knowledge.exports.services import KbService

DIMENSION = 4

def _agent_mock(agent_id: str, kb_id: str | None, threshold: float = 0.04) -> MagicMock:
    agent = MagicMock()
    agent.id = agent_id
    agent.workspace_id = "ws_123"
    agent.kb_id = kb_id
    agent.top_k = 3
    agent.similarity_threshold = threshold
    agent.temperature = 0.7
    agent.system_prompt = "You are Basjoo assistant."
    agent.enable_context = False  # Disable history for simpler tests
    agent.api_key = "test_key"
    agent.api_base = "https://api.test.com"
    agent.model = "test-model"
    agent.rate_limit_per_minute = 0
    agent.restricted_reply = None
    agent.deleted_at = None
    agent.is_deleted = False
    agent.is_active = True
    return agent

def _patched_chat_deps(agent: MagicMock):
    """Patch the chat endpoint's db/quota/session seams around *agent*."""
    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = agent
    mock_session.execute.return_value = mock_result

    # #62: there is no daily message quota to stub — `check_quota` is gone.
    mock_chat_session = MagicMock()
    mock_chat_session.id = "session_123"
    mock_chat_session.status = "active"

    mock_get_db = patch("app.core.database.get_db")
    mock_session_fn = patch("app.modules.chat.services.sessions.ChatSessionService.get_or_create")

    return mock_session, mock_get_db, mock_session_fn, mock_chat_session

@pytest.mark.asyncio
async def test_playground_chat_uses_kb_context_after_indexing():
    """E2E-style test: After KB documents are indexed, chat uses the content.

    This test mocks the Qdrant layer to simulate indexed content without
    needing actual embedding/Qdrant infrastructure.
    """
    from app.modules.chat.exports.services import ChatService
    from app.modules.chat.schemas import ChatRequest
    mock_agent = _agent_mock("agent_with_kb", "kb_456")

    chat_request = ChatRequest(
        agent_id="agent_with_kb",
        message="What is the BasjooPlaygroundTestPhrase?",
        session_id=None,
        params={},
    )

    mock_http_request = MagicMock()
    mock_http_request.headers.get.return_value = ""

    mock_session, get_db_p, session_p, chat_session = _patched_chat_deps(
        mock_agent
    )

    with get_db_p as mock_get_db:
        mock_get_db.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_get_db.return_value.__aexit__ = AsyncMock(return_value=False)
        with session_p as mock_session_fn:
            mock_session_fn.return_value = chat_session
            with patch("app.modules.chat.services.chat.KbRetrievalService") as mock_kb_svc_cls:
                mock_kb_svc = MagicMock()
                # Simulate retrieval returning content from an indexed document
                mock_kb_svc.retrieve = AsyncMock(
                    return_value=[
                        {
                            "text": "The BasjooPlaygroundTestPhrase is 'knowledge-verified-2024' and proves KB retrieval works.",
                            "doc_id": "doc_indexed_001",
                            "chunk_index": 0,
                            "score": 0.042,
                            "filename": "verified_knowledge.txt",
                        }
                    ]
                )
                mock_kb_svc_cls.return_value = mock_kb_svc

                result = await ChatService(mock_session
                ).prepare_request(
                    chat_request, mock_http_request)

                # Проверить, что retrieval вызван с правильными параметрами
                mock_kb_svc.retrieve.assert_called_once()
                call_args = mock_kb_svc.retrieve.call_args[1]
                assert call_args["agent_id"] == "agent_with_kb"
                assert call_args["top_k"] == 3
                assert call_args["threshold"] == 0.04
                # KB id — весь scope: tenant нигде не прокидывается.
                assert "tenant_id" not in call_args
                assert set(call_args) == {"agent_id", "query", "top_k", "threshold"}

                # Проверить, что system message включает контекст БЗ
                messages = result.get("messages", [])
                assert len(messages) > 0
                system_msg = messages[0]
                assert system_msg["role"] == "system"
                system_content = system_msg["content"]

                # Уникальная тестовая фраза должна быть в system message
                assert "BasjooPlaygroundTestPhrase" in system_content
                assert "knowledge-verified-2024" in system_content
                assert "справочн" in system_content.lower() or "источник" in system_content.lower() or "background" in system_content.lower()

class RecordingParser:
    def __init__(self):
        self.calls: list[dict] = []

    async def embed_texts(self, texts, model, base_url, api_key=None):
        self.calls.append(
            {
                "texts": list(texts),
                "model": model,
                "base_url": base_url,
                "api_key": api_key,
            }
        )
        return [[0.1] * DIMENSION for _ in texts]

class RecordingQdrant:
    def __init__(self, hits=None):
        self.calls: list[dict] = []
        self.hits = hits if hits is not None else []

    async def search_kb(self, **kwargs):
        self.calls.append(dict(kwargs))
        return list(self.hits)

async def _workspace(email: str) -> int:
    async with database.AsyncSessionLocal() as session:
        workspace = Workspace(name=f"WS {email}", owner_email=email)
        session.add(workspace)
        await session.flush()
        session.add(WorkspaceQuota(workspace_id=workspace.id))
        await session.commit()
        return workspace.id

async def _kb(workspace_id: int, name: str) -> str:
    kb = await KbService().create_knowledge_base(
        workspace_id,
        name,
        embedding_provider="jina",
        embedding_model="jina-embeddings-v3",
        embedding_base_url="https://api.jina.ai/v1",
        embedding_api_key=encrypt_api_key("integration-key"),
        embedding_dimension=DIMENSION,
    )
    return kb.id

async def _agent(
    workspace_id: int, name: str, kb_id: str | None = None, threshold: float | None = None
) -> str:
    async with database.AsyncSessionLocal() as session:
        agent = Agent(
            workspace_id=workspace_id,
            name=name,
            model="deepseek-v4-flash",
            api_base="https://api.deepseek.com/v1",
            provider_type="deepseek",
            similarity_threshold=threshold,
            kb_id=kb_id,
        )
        session.add(agent)
        await session.commit()
        return agent.id

@pytest.mark.integration
@pytest.mark.asyncio
async def test_chat_kb_context_needs_no_tenant(setup_test_db):
    """Retrieval reaches the right KB with no tenant identity anywhere.

    Replaces `test_chat_kb_context_with_tenant_isolation`, which pinned the
    deleted contract: it asserted a retrieve(tenant_id="tenant_b") call against a
    KB owned by "tenant_a" returned [], and that the same call with the matching
    tenant succeeded. Both halves are now meaningless — `tenant_id` is not a
    parameter any more. What still matters is that a KB is reachable purely by
    the agent's binding, and that the vector store is asked for that KB and no
    other scope.
    """
    workspace_id = await _workspace("chat-integration@example.com")
    kb_id = await _kb(workspace_id, "Integration KB")
    agent_id = await _agent(workspace_id, "Integration Agent", kb_id=kb_id)

    parser = RecordingParser()
    qdrant = RecordingQdrant(
        [
            {
                "score": 0.055,
                "payload": {
                    "text": "result",
                    "doc_id": "d1",
                    "chunk_index": 0,
                    "filename": "notes.txt",
                },
            }
        ]
    )
    service = KbRetrievalService()
    service.parser = parser
    service.qdrant = qdrant

    results = await service.retrieve(agent_id=agent_id, query="test", top_k=5)

    assert len(results) == 1
    assert results[0]["doc_id"] == "d1"
    assert [call["kb_id"] for call in qdrant.calls] == [kb_id]
    assert all("tenant_id" not in call for call in qdrant.calls)

@pytest.mark.integration
@pytest.mark.asyncio
async def test_chat_threshold_filtering_uses_agent_config(setup_test_db):
    """Similarity threshold from agent config should filter results appropriately.

    With RRF-style scores (0.01-0.05 range), a threshold of 0.6 would filter everything.
    This test ensures agent threshold (e.g., 0.03) is used instead of hardcoded 0.6.
    """
    workspace_id = await _workspace("chat-threshold@example.com")
    kb_id = await _kb(workspace_id, "Threshold KB")
    agent_id = await _agent(
        workspace_id, "Threshold Agent", kb_id=kb_id, threshold=0.03
    )

    qdrant = RecordingQdrant(
        [
            {
                "score": 0.045,
                "payload": {"text": "high relevance", "doc_id": "d1", "chunk_index": 0},
            },
            {
                "score": 0.035,
                "payload": {"text": "medium relevance", "doc_id": "d2", "chunk_index": 0},
            },
            {
                "score": 0.025,
                "payload": {"text": "low relevance", "doc_id": "d3", "chunk_index": 0},
            },
            {
                "score": 0.015,
                "payload": {"text": "very low", "doc_id": "d4", "chunk_index": 0},
            },
        ]
    )
    service = KbRetrievalService()
    service.parser = RecordingParser()
    service.qdrant = qdrant

    results = await service.retrieve(agent_id=agent_id, query="test", top_k=5)

    # With threshold 0.03, should get 0.045, 0.035 (2 results)
    assert len(results) == 2
    scores = [r["score"] for r in results]
    assert all(s >= 0.03 for s in scores)

@pytest.mark.asyncio
async def test_kb_ingestion_to_retrieval_regression_path():
    """Verify the full ingestion-to-retrieval regression path is intact.

    This test proves that:
    1. Ready KB document content with a unique phrase is passed into chat KB context
    2. Failed ingestion is distinguishable from chat defects (no context injected for failed docs)
    3. Playground query proves the retrieval path was used by checking response content
    """
    from app.modules.chat.exports.services import ChatService
    from app.modules.chat.schemas import ChatRequest
    # Use a unique phrase that would only appear from successfully indexed content
    unique_test_phrase = "KB_INGESTION_VERIFICATION_2024_UNIQUE_PHRASE"

    mock_agent = _agent_mock("agent_ingestion_regression", "kb_regression_789", 0.04)
    mock_agent.top_k = 5

    # Query that would require knowledge from the KB
    chat_request = ChatRequest(
        agent_id="agent_ingestion_regression",
        message=f"What is the {unique_test_phrase}?",
        session_id=None,
        params={},
    )

    mock_http_request = MagicMock()
    mock_http_request.headers.get.return_value = ""

    mock_session, get_db_p, session_p, chat_session = _patched_chat_deps(
        mock_agent
    )

    with get_db_p as mock_get_db:
        mock_get_db.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_get_db.return_value.__aexit__ = AsyncMock(return_value=False)
        with session_p as mock_session_fn:
            mock_session_fn.return_value = chat_session
            # Simulate KB retrieval returning content from a "ready" indexed document
            with patch("app.modules.chat.services.chat.KbRetrievalService") as mock_kb_svc_cls:
                mock_kb_svc = MagicMock()
                mock_kb_svc.retrieve = AsyncMock(
                    return_value=[
                        {
                            "text": f"The {unique_test_phrase} is 'verification_successful' and proves the KB retrieval pipeline is working correctly.",
                            "doc_id": "doc_ready_789",
                            "chunk_index": 0,
                            "score": 0.065,
                            "filename": "indexed_document.txt",
                        }
                    ]
                )
                mock_kb_svc_cls.return_value = mock_kb_svc

                result = await ChatService(mock_session
                ).prepare_request(
                    chat_request, mock_http_request)

                # Проверить, что retrieval вызван с правильными параметрами
                mock_kb_svc.retrieve.assert_called_once()
                call_args = mock_kb_svc.retrieve.call_args[1]
                assert call_args["agent_id"] == "agent_ingestion_regression"
                # Scope — привязка KB; tenant не прокидывается.
                assert "tenant_id" not in call_args
                assert call_args["threshold"] == 0.04

                # Проверить, что system message включает контекст БЗ
                messages = result.get("messages", [])
                assert len(messages) > 0

                system_msg = messages[0]
                assert system_msg["role"] == "system"
                system_content = system_msg["content"]

                # KEY ASSERTION: The unique test phrase from the ready document
                # must be present in the system message, proving the retrieval
                # path was used and the content was injected
                assert unique_test_phrase in system_content, (
                    f"CRITICAL: Unique test phrase '{unique_test_phrase}' from ready KB "
                    f"document is NOT in system message. This indicates the ingestion-to-"
                    f"retrieval path is BROKEN. System content: {system_content[:300]}..."
                )

                # Verify the content includes KB context markers
                assert "справочн" in system_content.lower() or "источник" in system_content.lower(), (
                    "System message should contain KB context marker"
                )

                # Verify source metadata is preserved
                assert "indexed_document.txt" in system_content, (
                    "Source filename should be preserved in KB context"
                )

@pytest.mark.asyncio
async def test_chat_context_ignores_a_document_that_failed_ingestion():
    """A document that failed ingestion contributes no context.

    Pins the second half of the old regression test: with nothing ready in the KB
    (the failed document never produced vectors), the retrieval seam returns [] and
    the system message says so instead of inventing content.
    """
    from app.modules.chat.exports.services import ChatService
    from app.modules.chat.schemas import ChatRequest
    mock_agent = _agent_mock("agent_failed_ingestion", "kb_failed_789", 0.04)

    chat_request = ChatRequest(
        agent_id="agent_failed_ingestion",
        message="What does the failed document say?",
        session_id=None,
        params={},
    )

    mock_http_request = MagicMock()
    mock_http_request.headers.get.return_value = ""

    mock_session, get_db_p, session_p, chat_session = _patched_chat_deps(
        mock_agent
    )

    with get_db_p as mock_get_db:
        mock_get_db.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_get_db.return_value.__aexit__ = AsyncMock(return_value=False)
        with session_p as mock_session_fn:
            mock_session_fn.return_value = chat_session
            with patch("app.modules.chat.services.chat.KbRetrievalService") as mock_kb_svc_cls:
                mock_kb_svc = MagicMock()
                mock_kb_svc.retrieve = AsyncMock(return_value=[])
                mock_kb_svc_cls.return_value = mock_kb_svc

                result = await ChatService(mock_session
                ).prepare_request(
                    chat_request, mock_http_request)

                mock_kb_svc.retrieve.assert_called_once()
                system_content = result["messages"][0]["content"]
                assert "не найдено релевантной информации" in system_content.lower()
