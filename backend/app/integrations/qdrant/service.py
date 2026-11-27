"""Управление Qdrant collection с изоляцией per-KB. Идемпотентность + Cosine + guard размерности."""

import logging

from app.core.logging import safe_error_message
import uuid

from app.core.config import settings
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import (
    CollectionInfo,
    Distance,
    FieldCondition,
    Filter,
    MatchValue,
    PointStruct,
    VectorParams,
)

logger = logging.getLogger(__name__)

def get_embedding_dimension(model: str) -> int:
    """Маппинг модель → размерность вектора. Только для миграции/бэкфилла старых данных.

    Живые пути передают ИЗМЕРЕННУЮ ширину в :meth:`QdrantKbService.ensure_collection`,
    а не выводят её из имени модели.
    """
    m = (model or "").lower()
    if "jina-embeddings-v2-base-en" in m:
        return 768
    if "text-embedding-3-large" in m:
        return 3072
    if "text-embedding-3-small" in m or "ada" in m:
        return 1536
    if "bge-m3" in m or "bge_m3" in m:
        return 1024
    # Self-hosted TEI granite-embedding-97m (384 dims) — migration mapping only,
    # live paths still persist the MEASURED width.
    if "granite-embedding-97m" in m:
        return 384
    if "jina" in m:
        return 1024
    return 1024  # safe default

def _short_collection_suffix(kb_id: str) -> str:
    """Суффикс: первые 12 символов id KB без дефисов."""
    return kb_id.replace("-", "")[:12] if "-" in kb_id else kb_id[:12]

def get_kb_collection_name(kb_id: str) -> str:
    """Имя Qdrant collection для KB (kb_ + первые 12 символов ID без дефисов)."""
    return f"kb_{_short_collection_suffix(kb_id)}"

def get_qa_collection_name(kb_id: str) -> str:
    """Кураторский Q&A — отдельная collection (``qa_<12 hex>``).

    Те же правила имени, что у KB: один kb_id → пара collection; формулировки
    посетителя ищутся отдельно от chunks сайта (#39).
    """
    return f"qa_{_short_collection_suffix(kb_id)}"

class QdrantKbService:
    def __init__(self):
        self.client = AsyncQdrantClient(
            url=settings.qdrant_url,
            api_key=settings.qdrant_api_key,
            timeout=int(settings.qdrant_timeout),
        )

    async def ensure_collection(self, kb_id: str, dimension: int) -> str:
        """Идемпотентное создание collection; dimension — измеренная ширина вектора.

        - нет → создать с ``dimension``;
        - есть и размерность совпадает → идемпотентный return;
        - есть, но размерность другая → ``RuntimeError`` (сначала reset).
        """
        return await self._ensure_named_collection(
            get_kb_collection_name(kb_id), dimension
        )

    async def _ensure_named_collection(
        self, collection_name: str, dimension: int
    ) -> str:
        """Идемпотентное создание именованной collection с проверкой размерности."""
        dimension = int(dimension)

        existing_size = await self._existing_vector_size(collection_name)
        if existing_size is not None:
            if existing_size != dimension:
                raise RuntimeError(
                    f"collection {collection_name} has dimension {existing_size}, "
                    f"expected {dimension}; use reset"
                )
            logger.info(
                "Коллекция Qdrant '%s' уже существует (dim=%s)",
                collection_name,
                dimension,
            )
            return collection_name

        await self.client.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(size=dimension, distance=Distance.COSINE),
        )
        logger.info(
            "Создана коллекция Qdrant '%s' (dim=%s, Cosine)",
            collection_name,
            dimension,
            extra={"event": "qdrant.collection.created"},
        )
        return collection_name

    async def _existing_vector_size(self, collection_name: str) -> int | None:
        """Ширина вектора collection или None, если её нет."""
        try:
            info: CollectionInfo | None = await self.client.get_collection(
                collection_name
            )
        except Exception:
            return None  # нет collection — создаст caller

        if not info:
            return None

        vectors_config = getattr(getattr(info, "config", None), "params", None)
        vectors_config = getattr(vectors_config, "vectors", None)
        size = getattr(vectors_config, "size", None)
        if size is None:
            return None
        return int(size)

    async def batch_upsert_points(
        self, kb_id: str, points: list[dict], batch_size: int = 100
    ) -> int:
        """Пакетный upsert (до 100 за вызов). Returns: число записанных точек."""
        collection_name = get_kb_collection_name(kb_id)
        total = 0
        for i in range(0, len(points), batch_size):
            batch = points[i : i + batch_size]
            qdrant_points = [
                PointStruct(
                    id=p.get("id") or str(uuid.uuid4()),
                    vector=p["vector"],
                    payload=p["payload"],
                )
                for p in batch
            ]
            await self.client.upsert(
                collection_name=collection_name, points=qdrant_points
            )
            total += len(batch)
        return total

    async def delete_points_by_doc_id(self, kb_id: str, doc_id: str) -> int:
        """Удалить точки по doc_id (filter). Returns: индикатор успеха (best-effort)."""
        collection_name = get_kb_collection_name(kb_id)
        flt = Filter(
            must=[FieldCondition(key="doc_id", match=MatchValue(value=doc_id))]
        )
        try:
            await self.client.delete(
                collection_name=collection_name,
                points_selector=flt,
            )
            return 1  # признак успеха
        except Exception as e:
            logger.warning("Удаление Qdrant не удалось для doc %s: %s", doc_id, safe_error_message(e))
            return 0

    # ---- curated Q&A index (#39) ------------------------------------------

    async def ensure_qa_collection(self, kb_id: str, dimension: int) -> str:
        """Идемпотентно создать Q&A-collection KB с измеренной размерностью."""
        return await self._ensure_named_collection(
            get_qa_collection_name(kb_id), dimension
        )

    async def upsert_qa_point(
        self, kb_id: str, qa_id: str, vector: list[float], payload: dict
    ) -> None:
        """Upsert одной точки для кураторской пары."""
        await self.client.upsert(
            collection_name=get_qa_collection_name(kb_id),
            points=[PointStruct(id=qa_id, vector=vector, payload=payload)],
        )

    async def set_qa_payload(self, kb_id: str, qa_id: str, payload: dict) -> bool:
        """Обновить payload точки без re-embed.

        Вектор только по вопросу — правка ответа не тянет повторный вызов провайдера.
        Returns:
            False, если точки/collection нет (caller — полный sync).
        """
        try:
            await self.client.set_payload(
                collection_name=get_qa_collection_name(kb_id),
                payload=payload,
                points=[qa_id],
            )
            return True
        except Exception as e:
            logger.warning("Обновление QA payload Qdrant не удалось для %s: %s", qa_id, safe_error_message(e))
            return False

    async def delete_qa_point(self, kb_id: str, qa_id: str) -> bool:
        """Удалить точку пары Q&A (best-effort, идемпотентно)."""
        try:
            await self.client.delete(
                collection_name=get_qa_collection_name(kb_id),
                points_selector=[qa_id],
            )
            return True
        except Exception as e:
            logger.warning("Удаление QA Qdrant не удалось для %s: %s", qa_id, safe_error_message(e))
            return False

    async def search_qa(
        self, kb_id: str, query_vector: list[float], top_k: int = 3
    ) -> list[dict]:
        """Поиск по Q&A-collection KB. Returns: [{id, score, payload}] (может быть [])."""
        collection_name = get_qa_collection_name(kb_id)
        qfilter = Filter(
            must=[FieldCondition(key="kb_id", match=MatchValue(value=kb_id))]
        )
        try:
            response = await self.client.query_points(
                collection_name=collection_name,
                query=query_vector,
                query_filter=qfilter,
                limit=top_k,
                with_payload=True,
                with_vectors=False,
            )
            return [
                {"id": h.id, "score": h.score, "payload": h.payload or {}}
                for h in response.points
            ]
        except Exception as e:
            # Нет коллекции — пустой Q&A-индекс, не ошибка.
            logger.info("Поиск QA Qdrant пропущен для kb=%s: %s", kb_id, safe_error_message(e))
            return []

    async def delete_qa_collection(self, kb_id: str) -> bool:
        """Идемпотентное удаление Q&A-collection (cascade при удалении KB)."""
        try:
            await self.client.delete_collection(get_qa_collection_name(kb_id))
            return True
        except Exception as e:
            logger.info("Удаление QA-коллекции Qdrant пропущено для kb=%s: %s", kb_id, safe_error_message(e))
            return False

    async def delete_collection(self, kb_id: str) -> bool:
        """Идемпотентное удаление collection (cascade delete KB)."""
        collection_name = get_kb_collection_name(kb_id)
        try:
            await self.client.delete_collection(collection_name)
            return True
        except Exception:
            return False

    async def search_kb(
        self,
        kb_id: str,
        query_vector: list[float],
        top_k: int = 5,
    ) -> list[dict]:
        """Поиск по collection KB (изоляция — отдельная collection на KB).

        Returns:
            Список {id, score, payload}; векторы не возвращаются.
        """
        collection_name = get_kb_collection_name(kb_id)
        qfilter = Filter(
            must=[FieldCondition(key="kb_id", match=MatchValue(value=kb_id))]
        )
        try:
            response = await self.client.query_points(
                collection_name=collection_name,
                query=query_vector,
                query_filter=qfilter,
                limit=top_k,
                with_payload=True,
                with_vectors=False,
            )
            return [
                {"id": h.id, "score": h.score, "payload": h.payload or {}}
                for h in response.points
            ]
        except Exception as e:
            logger.warning("Поиск Qdrant не удался для kb=%s: %s", kb_id, safe_error_message(e))
            return []
