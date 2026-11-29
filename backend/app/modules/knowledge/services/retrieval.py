"""RAG-retrieval KB: агент → KB, эмбеддинг запроса конфигом KB, поиск в collection, фильтр по порогу.

Параметра tenant нет: KB привязана к workspace и живёт в отдельной Qdrant-collection —
физическая изоляция вместо старого payload-фильтра по tenant.
"""

import logging

from app.core.logging import safe_error_message
from typing import Any

import app.core.database as database
from app.integrations.embeddings.document_parser import DocumentParser
from app.modules.knowledge.services.documents import get_embedding_api_key
from app.modules.knowledge.repositories import KnowledgeRepository
from app.modules.knowledge.services.kb import KbService
from app.integrations.qdrant.service import QdrantKbService

logger = logging.getLogger(__name__)

class KbRetrievalService:
    def __init__(self):
        self.parser = DocumentParser()
        self.qdrant = QdrantKbService()
        self.kb_svc = KbService()
        self.default_threshold = 0.6  # запасной дефолт; предпочтителен порог агента

    async def retrieve(
        self,
        agent_id: str,
        query: str,
        top_k: int = 5,
        threshold: float | None = None,
    ) -> list[dict[str, Any]]:
        """Топ-K чанков из KB, привязанной к *agent_id*.

        Returns:
            ``[{"text", "doc_id", "chunk_index", "score", "filename"?}, ...]``;
            ``[]``, если у агента нет ``kb_id`` или проверка не прошла.
        """
        if not agent_id:
            return []

        async with database.AsyncSessionLocal() as session:
            from app.modules.agents.exports.services import AgentService

            # 1. Агент, затем KB по Agent.kb_id (без join чужой модели в knowledge-repo)
            agent = await AgentService(session).get_row_by_id(agent_id)
            if not agent:
                logger.info("Агент %s не найден", agent_id)
                return []
            kb = (
                await KnowledgeRepository(session).get_by_id(agent.kb_id)
                if agent.kb_id
                else None
            )

            if not agent.kb_id or not kb:
                logger.info(
                    "Агент %s без привязанной KB, пустой retrieval",
                    agent_id,
                )
                return []

            # 2. Эмбеддинг запроса конфигом и ключом KB
            api_key = get_embedding_api_key(kb)

            try:
                embeddings = await self.parser.embed_texts(
                    [query], kb.embedding_model, kb.embedding_base_url, api_key=api_key
                )
                if not embeddings:
                    return []
                query_vec = embeddings[0]
            except Exception as e:
                logger.warning("Ошибка эмбеддинга запроса: %s", safe_error_message(e))
                return []

            # 3. Поиск в collection KB (физическая изоляция, фильтр kb_id в payload)
            raw_hits = await self.qdrant.search_kb(
                kb_id=kb.id,
                query_vector=query_vec,
                top_k=top_k * 2,  # запас под фильтр по порогу
            )

            # 4. Порог и обрезка до top_k
            # Явный threshold > конфиг агента > дефолт сервиса
            agent_threshold = getattr(agent, "similarity_threshold", None)
            if threshold is not None:
                eff_threshold = threshold
            elif agent_threshold is not None:
                eff_threshold = agent_threshold
            else:
                eff_threshold = self.default_threshold

            results = []
            for h in raw_hits:
                p = h.get("payload", {})
                score = h.get("score", 0.0)
                if score < eff_threshold:
                    continue
                results.append(
                    {
                        "text": p.get("text", ""),
                        "doc_id": p.get("doc_id", ""),
                        "chunk_index": p.get("chunk_index", 0),
                        "score": round(score, 4),
                        "filename": p.get("filename"),
                        # metadata источника для UI
                        "source_type": p.get("source_type", "file"),
                        "source_url": p.get("source_url", ""),
                        "source_title": p.get("source_title", ""),
                    }
                )
                if len(results) >= top_k:
                    break

            logger.info(
                "KB retrieve agent=%s kb=%s: %s чанков (threshold=%s)",
                agent_id,
                kb.id,
                len(results),
                eff_threshold,
                extra={"event": "knowledge.retrieve.completed", "agent_id": agent_id, "kb_id": kb.id, "results_count": len(results)},
            )
            return results
