"""Кураторский индекс Q&A (#39): отдельная collection, поиск по сырому сообщению.

Пара — не `KbDocument`. Эмбеддится отдельно и ищется в своём индексе, чтобы
near-miss не размывался чанками сайта; hit можно вставить выше обычных
пассажей `[source N]` с приоритетом «предпочесть этот ответ».

Всё векторное идёт через `QdrantKbService` — второго Qdrant-клиента в коде нет
намеренно.
"""

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import app.core.database as database
from app.modules.knowledge.models import KnowledgeBase, QaItem
from app.modules.workspaces.models import WorkspaceQuota
from app.integrations.embeddings.document_parser import DocumentParser
from app.modules.knowledge.document_processor import get_embedding_api_key
from app.integrations.qdrant.service import QdrantKbService

logger = logging.getLogger(__name__)

# Слот в промпте — только при реальном матче; 0.75 — дефолт (иначе near-miss бьёт все chunks).
QA_SIMILARITY_THRESHOLD = 0.75
QA_SEARCH_LIMIT = 3

def qa_embedding_hash(text: str) -> str:
    """sha256 текста, ушедшего провайдеру (пропуск повторного embed)."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()

async def embed_qa_texts(
    kb: KnowledgeBase | None, texts: list[str]
) -> list[list[float]]:
    """Эмбеддинг *texts* моделью/base URL/ключом KB.

    Обёртка над `DocumentParser.embed_texts`, чтобы Q&A-индекс не уехал
    на другой провайдер, чем у владеющей KB.
    """
    if not kb or not texts:
        return []
    api_key = get_embedding_api_key(kb)
    return await DocumentParser().embed_texts(
        texts, kb.embedding_model, kb.embedding_base_url, api_key=api_key
    )

def _qa_payload(item: QaItem) -> dict[str, Any]:
    return {
        "qa_id": item.id,
        "kb_id": item.kb_id,
        "question": item.question,
        "answer": item.answer,
    }

class QaService:
    def __init__(self):
        self.qdrant = QdrantKbService()

    async def _load_kb(self, db: AsyncSession, kb_id: str) -> KnowledgeBase | None:
        return await db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == kb_id))

    async def sync_item(self, item: QaItem, db: AsyncSession) -> None:
        """Embed вопроса и upsert одной точки в ``qa_<hex>``.

        `enabled=False` — удаление точки. Пропуск embed при совпадении `embedding_hash` с вопросом:
        правка только ответа без round-trip к провайдеру.
        """
        kb = await self._load_kb(db, item.kb_id)
        if not kb:
            logger.warning("Q&A sync пропущен: KB %s не найдена", item.kb_id)
            return

        if not item.enabled:
            await self.qdrant.delete_qa_point(item.kb_id, item.id)
            return

        new_hash = qa_embedding_hash(item.question)
        if item.embedding_hash == new_hash and item.embedding_hash is not None:
            # Вектор в Qdrant; мог измениться только payload.
            if await self.qdrant.set_qa_payload(
                item.kb_id, item.id, _qa_payload(item)
            ):
                return
            # Нет точки/collection (reset KB) — пересборка ниже.

        vectors = await embed_qa_texts(kb, [item.question])
        if not vectors:
            logger.warning(
                "Q&A sync пропущен: эмбеддинг пуст для пары %s", item.id
            )
            return

        dimension = int(
            getattr(kb, "embedding_dimension", None) or len(vectors[0])
        )
        await self.qdrant.ensure_qa_collection(item.kb_id, dimension)
        await self.qdrant.upsert_qa_point(
            item.kb_id, item.id, vectors[0], _qa_payload(item)
        )
        item.embedding_hash = new_hash

    async def delete_item(self, item: QaItem, db: AsyncSession) -> None:
        """Удалить точку пары; исключения не пробрасываются в транзакцию вызывающего."""
        await self.qdrant.delete_qa_point(item.kb_id, item.id)

    async def search(
        self,
        kb_id: str,
        query: str,
        threshold: float = QA_SIMILARITY_THRESHOLD,
        limit: int = QA_SEARCH_LIMIT,
    ) -> list[dict[str, Any]]:
        """Поиск в кураторском индексе KB по сырой фразе посетителя.

        Returns: ``[{"qa_id", "question", "answer", "score"}]`` выше *threshold*.
        Ошибка embed/поиска — лог и «нет хитов»; chat не падает из-за Q&A.
        """
        if not kb_id or not (query or "").strip():
            return []

        try:
            async with database.AsyncSessionLocal() as session:
                kb = await self._load_kb(session, kb_id)
                if not kb:
                    return []
            vectors = await embed_qa_texts(kb, [query])
            if not vectors:
                return []
            hits = await self.qdrant.search_qa(kb_id, vectors[0], top_k=limit)
        except Exception as error:  # embedding provider, Qdrant, or DB down
            logger.warning("Q&A поиск не удался для kb=%s: %s", kb_id, error)
            return []

        results: list[dict[str, Any]] = []
        for hit in hits:
            score = float(hit.get("score") or 0.0)
            if score < threshold:
                continue
            payload = hit.get("payload") or {}
            results.append(
                {
                    "qa_id": payload.get("qa_id") or hit.get("id"),
                    "question": payload.get("question", ""),
                    "answer": payload.get("answer", ""),
                    "score": round(score, 4),
                }
            )
        return results[:limit]

    async def record_hit(self, qa_id: str, db: AsyncSession) -> None:
        """Учёт выдачи пары: ``hits += 1`` и ``last_hit_at``."""
        item = await db.get(QaItem, qa_id)
        if not item:
            return
        item.hits = (item.hits or 0) + 1
        item.last_hit_at = datetime.now(timezone.utc)
        await db.commit()

    async def max_items_reached(self, workspace_id: int, db: AsyncSession) -> bool:
        """True, если фактическое число `qa_items` в workspace достигло квоты.

        `max_qa_items` — лимит пар, считается по строкам, не по колонке-счётчику.
        """
        quota = await db.scalar(
            select(WorkspaceQuota).where(
                WorkspaceQuota.workspace_id == workspace_id
            )
        )
        if not quota or quota.max_qa_items is None:
            return False
        used = await db.scalar(
            select(func.count(QaItem.id)).join(
                KnowledgeBase, KnowledgeBase.id == QaItem.kb_id
            ).where(KnowledgeBase.workspace_id == workspace_id)
        )
        return (used or 0) >= int(quota.max_qa_items)
