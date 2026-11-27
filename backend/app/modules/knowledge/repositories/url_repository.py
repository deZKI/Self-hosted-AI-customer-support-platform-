"""Репозиторий URLSource / связанных документов: без commit/rollback."""

from __future__ import annotations

from typing import Optional, Sequence

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge.constants import url_document_filename
from app.modules.knowledge.models import KbDocument, KnowledgeBase, URLSource
from app.modules.knowledge.repositories.document_repository import DocumentRepository


class UrlRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._docs = DocumentRepository(session)

    async def create_source(
        self, source: URLSource, *, flush: bool = False
    ) -> URLSource:
        """Создать URL-источник.

        ``flush=True`` — когда нужен id до commit (очередь refetch).
        """
        self._session.add(source)
        if flush:
            await self._session.flush()
        return source

    async def delete_source(self, source: URLSource) -> None:
        await self._session.delete(source)

    async def refresh(self, entity: object) -> None:
        await self._session.refresh(entity)

    async def get_by_id(self, url_id: int) -> Optional[URLSource]:
        return await self._session.get(URLSource, url_id)

    async def get_in_kb(self, kb_id: str, url_id: int) -> Optional[URLSource]:
        source = await self.get_by_id(url_id)
        if source is None or source.kb_id != kb_id:
            return None
        return source

    async def get_kb(self, kb_id: str) -> Optional[KnowledgeBase]:
        result = await self._session.execute(
            select(KnowledgeBase).where(KnowledgeBase.id == kb_id)
        )
        return result.scalar_one_or_none()

    async def list_by_kb(self, kb_id: str) -> Sequence[URLSource]:
        result = await self._session.execute(
            select(URLSource).where(URLSource.kb_id == kb_id)
        )
        return result.scalars().all()

    async def list_page(
        self, kb_id: str, *, skip: int = 0, limit: int = 100
    ) -> Sequence[URLSource]:
        result = await self._session.execute(
            select(URLSource)
            .where(URLSource.kb_id == kb_id)
            .order_by(URLSource.created_at.desc())
            .offset(skip)
            .limit(limit)
        )
        return result.scalars().all()

    async def count_by_kb(self, kb_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count(URLSource.id)).where(URLSource.kb_id == kb_id)
                )
            )
            or 0
        )

    async def count_indexed(self, kb_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count(URLSource.id)).where(
                        URLSource.kb_id == kb_id,
                        URLSource.is_indexed.is_(True),
                    )
                )
            )
            or 0
        )

    async def sum_content_length(self, kb_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.sum(func.length(URLSource.content))).where(
                        URLSource.kb_id == kb_id
                    )
                )
            )
            or 0
        )

    async def sum_success_content_length(self, kb_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.sum(func.length(URLSource.content))).where(
                        URLSource.kb_id == kb_id,
                        URLSource.status == "success",
                    )
                )
            )
            or 0
        )

    async def list_for_refetch(
        self, kb_id: str, url_ids: Optional[Sequence[int]] = None
    ) -> Sequence[URLSource]:
        query = select(URLSource).where(
            URLSource.kb_id == kb_id,
            URLSource.status.in_(["pending", "success", "failed"]),
        )
        if url_ids:
            query = query.where(URLSource.id.in_(list(url_ids)))
        result = await self._session.execute(query)
        return result.scalars().all()

    async def list_never_fetched(self) -> Sequence[URLSource]:
        result = await self._session.execute(
            select(URLSource).where(
                URLSource.status == "pending",
                URLSource.last_fetch_at.is_(None),
            )
        )
        return result.scalars().all()

    async def list_due_success(
        self, kb_id: str, *, older_than
    ) -> Sequence[URLSource]:
        from sqlalchemy import or_

        result = await self._session.execute(
            select(URLSource).where(
                URLSource.kb_id == kb_id,
                URLSource.status == "success",
                or_(
                    URLSource.last_fetch_at < older_than,
                    URLSource.last_fetch_at.is_(None),
                ),
            )
        )
        return result.scalars().all()

    async def list_success_not_indexed(self, kb_id: str) -> Sequence[URLSource]:
        result = await self._session.execute(
            select(URLSource).where(
                URLSource.kb_id == kb_id,
                URLSource.status == "success",
                URLSource.is_indexed.is_(False),
            )
        )
        return result.scalars().all()

    async def list_success_indexed(self, kb_id: str) -> Sequence[URLSource]:
        result = await self._session.execute(
            select(URLSource).where(
                URLSource.kb_id == kb_id,
                URLSource.status == "success",
                URLSource.is_indexed.is_(True),
            )
        )
        return result.scalars().all()

    async def get_document_fresh(
        self, kb_id: str, doc_id: str
    ) -> Optional[KbDocument]:
        return (
            await self._session.execute(
                select(KbDocument)
                .where(KbDocument.id == doc_id, KbDocument.kb_id == kb_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

    async def get_document_by_filename(
        self, kb_id: str, filename: str
    ) -> Optional[KbDocument]:
        return await self._session.scalar(
            select(KbDocument).where(
                KbDocument.kb_id == kb_id,
                KbDocument.filename == filename,
            )
        )

    async def find_by_kb_and_normalized(
        self, kb_id: str, normalized_url: str
    ) -> Optional[URLSource]:
        return await self._session.scalar(
            select(URLSource).where(
                URLSource.kb_id == kb_id,
                URLSource.normalized_url == normalized_url,
            )
        )

    async def list_by_ids(
        self, kb_id: str, url_ids: Sequence[int]
    ) -> Sequence[URLSource]:
        if not url_ids:
            return []
        result = await self._session.execute(
            select(URLSource).where(
                URLSource.kb_id == kb_id,
                URLSource.id.in_(list(url_ids)),
            )
        )
        return result.scalars().all()

    async def list_pending_or_due(
        self, kb_id: Optional[str] = None, *, due_before=None
    ) -> Sequence[URLSource]:
        """URL для refetch: pending или due по расписанию."""
        conditions = []
        if kb_id:
            conditions.append(URLSource.kb_id == kb_id)
        if due_before is not None:
            from sqlalchemy import or_

            conditions.append(
                or_(
                    URLSource.status == "pending",
                    URLSource.next_fetch_at.is_(None),
                    URLSource.next_fetch_at <= due_before,
                )
            )
        query = select(URLSource)
        if conditions:
            query = query.where(*conditions)
        result = await self._session.execute(query)
        return result.scalars().all()

    async def list_failed(self, kb_id: str) -> Sequence[URLSource]:
        result = await self._session.execute(
            select(URLSource).where(
                URLSource.kb_id == kb_id,
                URLSource.status == "error",
            )
        )
        return result.scalars().all()

    async def list_status(
        self, kb_id: str, status: str
    ) -> Sequence[URLSource]:
        result = await self._session.execute(
            select(URLSource).where(
                URLSource.kb_id == kb_id,
                URLSource.status == status,
            )
        )
        return result.scalars().all()

    async def delete_all_for_kb(self, kb_id: str) -> None:
        await self._session.execute(
            delete(URLSource).where(URLSource.kb_id == kb_id)
        )

    async def latest_url_document(
        self, kb_id: str, url_id: int
    ) -> Optional[KbDocument]:
        return (
            await self._session.execute(
                select(KbDocument)
                .where(
                    KbDocument.kb_id == kb_id,
                    KbDocument.filename == url_document_filename(url_id),
                )
                .order_by(KbDocument.created_at.desc(), KbDocument.id.desc())
                .limit(1)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

    async def list_stale_url_documents(
        self, kb_id: str, url_id: int, *, keep_doc_id: str
    ) -> Sequence[KbDocument]:
        result = await self._session.execute(
            select(KbDocument).where(
                KbDocument.kb_id == kb_id,
                KbDocument.filename == url_document_filename(url_id),
                KbDocument.id != keep_doc_id,
            )
        )
        return result.scalars().all()

    async def delete_chunks_for_doc(self, doc_id: str) -> None:
        await self._docs.delete_chunks_for_doc(doc_id)

    async def delete_document(self, doc: KbDocument) -> None:
        await self._docs.delete_document(doc)
