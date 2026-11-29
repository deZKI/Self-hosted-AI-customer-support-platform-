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
from typing import Any, Optional

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import app.core.database as database
from app.modules.knowledge.constants import MAX_QA_KEYWORD_LENGTH, MAX_QA_KEYWORDS
from app.modules.knowledge.models import KnowledgeBase, QaItem
from app.integrations.embeddings.document_parser import DocumentParser
from app.modules.knowledge.services.documents import get_embedding_api_key
from app.modules.knowledge.repositories import QaRepository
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
        from app.modules.knowledge.repositories import KnowledgeRepository

        return await KnowledgeRepository(db).get_by_id(kb_id)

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
        item = await QaRepository(db).get_item(qa_id)
        if not item:
            return
        item.hits = (item.hits or 0) + 1
        item.last_hit_at = datetime.now(timezone.utc)
        await db.commit()

    @staticmethod
    async def record_scripted_hit(
        qa_id: str | None, db: AsyncSession | None = None
    ) -> None:
        """Учёт scripted-выдачи; сбой счётчика не ломает ответ посетителю."""
        if not qa_id:
            return
        try:
            if db is not None:
                await QaService().record_hit(qa_id, db)
                return
            async with database.AsyncSessionLocal() as short_db:
                await QaService().record_hit(qa_id, short_db)
        except Exception as error:
            logger.warning(
                "Обновление счётчика scripted Q&A пропущено для %s: %s",
                qa_id,
                error,
            )

    async def max_items_reached(self, workspace_id: int, db: AsyncSession) -> bool:
        """True, если фактическое число `qa_items` в workspace достигло квоты.

        `max_qa_items` — лимит пар, считается по строкам, не по колонке-счётчику.
        """
        from app.modules.workspaces.exports.services import WorkspaceService

        quota = await WorkspaceService(db).get_quota_row(workspace_id)
        if not quota or quota.max_qa_items is None:
            return False
        used = await QaRepository(db).count_items_in_workspace(workspace_id)
        return used >= int(quota.max_qa_items)

    def validate_question(self, question: str, *, min_length: int) -> str:
        text = (question or "").strip()
        if len(text) < min_length:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Question must be at least {min_length} characters",
            )
        return text

    def validate_keywords(self, keywords: Optional[list[str]]) -> list[str]:
        """Нормализация, отказ, dedupe — write-time половина контракта #60."""
        from app.modules.knowledge.services.keyword_match import (
            MIN_KEYWORD_LENGTH,
            normalize,
        )

        if not keywords:
            return []
        normalised: list[str] = []
        seen: set[str] = set()
        for raw in keywords:
            if not isinstance(raw, str):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"keyword_too_short: {raw}",
                )
            keyword = normalize(raw)
            if len(keyword) < MIN_KEYWORD_LENGTH:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"keyword_too_short: {raw.strip()}",
                )
            if len(keyword) > MAX_QA_KEYWORD_LENGTH:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"keyword_too_long: {keyword}",
                )
            if keyword in seen:
                continue
            seen.add(keyword)
            normalised.append(keyword)
            if len(normalised) > MAX_QA_KEYWORDS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"too_many_keywords: {len(normalised)} > {MAX_QA_KEYWORDS}"
                    ),
                )
        return normalised

    async def sync_item_best_effort(self, item: QaItem, db: AsyncSession) -> None:
        """Сначала persist, потом индекс: сбой embed не должен потерять строку."""
        try:
            await self.sync_item(item, db)
            await db.commit()
            await db.refresh(item)
        except Exception as error:
            logger.warning("Q&A индексация пропущена для элемента %s: %s", item.id, error)
            await db.rollback()

    async def create_or_replace_item(
        self,
        db: AsyncSession,
        kb: KnowledgeBase,
        *,
        question: str,
        answer: str,
        keywords: Optional[list[str]] = None,
        source: str = "manual",
        source_message_id: Optional[int] = None,
    ) -> tuple[QaItem, bool]:
        """Вставка или обновление пары. Returns: ``(item, replaced)``."""
        repo = QaRepository(db)
        existing = await repo.find_by_question(kb.id, question)
        if existing:
            existing.answer = answer
            existing.enabled = True
            existing.source = source
            if keywords is not None:
                existing.keywords = list(keywords)
            if source_message_id is not None:
                existing.source_message_id = source_message_id
            await db.commit()
            await db.refresh(existing)
            return existing, True

        if await self.max_items_reached(kb.workspace_id, db):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Q&A item limit reached",
            )

        item = QaItem(
            kb_id=kb.id,
            question=question,
            answer=answer,
            enabled=True,
            keywords=list(keywords) if keywords else None,
            source=source,
            source_message_id=source_message_id,
        )
        try:
            await repo.create_item(item)
            await db.commit()
        except IntegrityError as error:
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Q&A item already exists",
            ) from error
        await db.refresh(item)
        return item, False

    async def update_item_fields(
        self,
        db: AsyncSession,
        item: QaItem,
        *,
        question: Optional[str] = None,
        answer: Optional[str] = None,
        enabled: Optional[bool] = None,
        keywords: Optional[list[str]] = None,
        keywords_set: bool = False,
    ) -> QaItem:
        """Обновить поля пары и зафиксировать транзакцию."""
        if question is not None:
            clash = await QaRepository(db).find_clash_id(item.kb_id, question, item.id)
            if clash:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Q&A item already exists",
                )
            item.question = question
        if answer is not None:
            item.answer = answer
        if enabled is not None:
            item.enabled = enabled
        if keywords_set:
            item.keywords = keywords or None
        await db.commit()
        await db.refresh(item)
        return item

    async def delete_item_fully(self, item: QaItem, db: AsyncSession) -> str:
        """Удалить точку вектора и строку; вернуть id."""
        qa_id_value = item.id
        await self.delete_item(item, db)
        await QaRepository(db).delete_item(item)
        await db.commit()
        return qa_id_value

    async def dismiss_unanswered(self, message, db: AsyncSession) -> None:
        message.is_unanswered = False
        await db.commit()
