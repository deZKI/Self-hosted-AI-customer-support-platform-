"""Репозиторий KbDocument / KbChunk: без commit/rollback."""

from __future__ import annotations

from typing import Optional, Sequence

from sqlalchemy import delete, func, or_, select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge.constants import URL_DOC_PREFIX
from app.modules.knowledge.models import KbChunk, KbDocument, KnowledgeBase


class DocumentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_document(self, doc: KbDocument) -> KbDocument:
        """Создать строку документа; flush — чтобы был id до записи файла."""
        self._session.add(doc)
        await self._session.flush()
        return doc

    async def insert_chunks(self, chunks: Sequence[KbChunk]) -> None:
        self._session.add_all(list(chunks))

    async def delete_document(self, doc: KbDocument) -> None:
        await self._session.delete(doc)

    async def refresh(self, entity: object) -> None:
        await self._session.refresh(entity)

    async def get_by_id(self, doc_id: str) -> Optional[KbDocument]:
        return await self._session.scalar(
            select(KbDocument).where(KbDocument.id == doc_id)
        )

    async def get_in_kb(self, kb_id: str, doc_id: str) -> Optional[KbDocument]:
        return await self._session.scalar(
            select(KbDocument).where(
                KbDocument.id == doc_id, KbDocument.kb_id == kb_id
            )
        )

    async def get_kb(self, kb_id: str) -> Optional[KnowledgeBase]:
        return await self._session.scalar(
            select(KnowledgeBase).where(KnowledgeBase.id == kb_id)
        )

    async def count_in_kb(self, kb_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count(KbDocument.id)).where(
                        KbDocument.kb_id == kb_id
                    )
                )
            )
            or 0
        )

    async def count_ready_in_kb(self, kb_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count(KbDocument.id)).where(
                        KbDocument.kb_id == kb_id,
                        KbDocument.status == "ready",
                    )
                )
            )
            or 0
        )

    async def count_chunks(self, kb_id: str) -> int:
        return int(
            (
                await self._session.scalar(
                    select(func.count()).where(KbChunk.kb_id == kb_id)
                )
            )
            or 0
        )

    async def mark_pending_for_kb(self, kb_id: str) -> None:
        await self._session.execute(
            sa_update(KbDocument)
            .where(KbDocument.kb_id == kb_id)
            .values(status="pending", chunk_count=0, error_message=None)
        )

    async def list_ids_for_kb(self, kb_id: str) -> list[str]:
        rows = await self._session.execute(
            select(KbDocument.id).where(KbDocument.kb_id == kb_id)
        )
        return [row[0] for row in rows.all()]

    async def list_by_filenames(
        self, kb_id: str, filenames: Sequence[str]
    ) -> Sequence[KbDocument]:
        if not filenames:
            return []
        result = await self._session.execute(
            select(KbDocument).where(
                KbDocument.kb_id == kb_id,
                KbDocument.filename.in_(list(filenames)),
            )
        )
        return result.scalars().all()

    async def list_url_like(self, kb_id: str) -> Sequence[KbDocument]:
        result = await self._session.execute(
            select(KbDocument).where(
                KbDocument.kb_id == kb_id,
                KbDocument.filename.like("url%"),
            )
        )
        return result.scalars().all()

    def _file_filters(
        self,
        kb_id: str,
        *,
        source: str = "all",
        source_agent_id: Optional[str] = None,
        exclude_url_docs: bool = True,
    ) -> list:
        filters = [KbDocument.kb_id == kb_id]
        if exclude_url_docs:
            filters.append(~KbDocument.filename.like(URL_DOC_PREFIX, escape="\\"))
        if source == "own" and source_agent_id is not None:
            filters.append(
                or_(
                    KbDocument.source_agent_id == source_agent_id,
                    KbDocument.source_agent_id.is_(None),
                )
            )
        return filters

    async def list_files(
        self,
        kb_id: str,
        *,
        skip: int = 0,
        limit: int = 100,
        source: str = "all",
        source_agent_id: Optional[str] = None,
    ) -> Sequence[KbDocument]:
        filters = self._file_filters(
            kb_id, source=source, source_agent_id=source_agent_id
        )
        result = await self._session.execute(
            select(KbDocument)
            .where(*filters)
            .order_by(KbDocument.created_at.desc(), KbDocument.id.desc())
            .offset(skip)
            .limit(limit)
        )
        return result.scalars().all()

    async def count_files(
        self,
        kb_id: str,
        *,
        source: str = "all",
        source_agent_id: Optional[str] = None,
    ) -> int:
        filters = self._file_filters(
            kb_id, source=source, source_agent_id=source_agent_id
        )
        return int(
            (
                await self._session.scalar(
                    select(func.count(KbDocument.id)).where(*filters)
                )
            )
            or 0
        )

    async def list_url_derived(
        self,
        kb_id: str,
        *,
        source_agent_id: Optional[str] = None,
        url_ids: Optional[Sequence[int]] = None,
    ) -> Sequence[KbDocument]:
        filters = [
            KbDocument.kb_id == kb_id,
            KbDocument.filename.like(URL_DOC_PREFIX, escape="\\"),
        ]
        if source_agent_id is not None:
            filters.append(KbDocument.source_agent_id == source_agent_id)
        if url_ids is not None:
            filters.append(
                KbDocument.filename.in_([f"url_{uid}.txt" for uid in url_ids])
            )
        result = await self._session.execute(select(KbDocument).where(*filters))
        return result.scalars().all()

    async def delete_chunks_for_docs(self, doc_ids: Sequence[str]) -> int:
        if not doc_ids:
            return 0
        result = await self._session.execute(
            delete(KbChunk).where(KbChunk.doc_id.in_(list(doc_ids)))
        )
        return int(result.rowcount or 0)

    async def delete_chunks_for_doc(self, doc_id: str) -> None:
        await self._session.execute(delete(KbChunk).where(KbChunk.doc_id == doc_id))

    async def delete_by_ids(self, doc_ids: Sequence[str]) -> None:
        if not doc_ids:
            return
        await self._session.execute(
            delete(KbDocument).where(KbDocument.id.in_(list(doc_ids)))
        )

    async def list_ids_by_statuses(
        self, statuses: Sequence[str], *, limit: int = 100
    ) -> Sequence[tuple[str, str]]:
        """Пары (doc_id, kb_id) для планировщика индексации."""
        result = await self._session.execute(
            select(KbDocument.id, KbDocument.kb_id)
            .where(KbDocument.status.in_(list(statuses)))
            .order_by(KbDocument.created_at.asc())
            .limit(limit)
        )
        return [(row[0], row[1]) for row in result.all()]

    async def sum_file_sizes(
        self,
        kb_id: str,
        *,
        source: str = "all",
        source_agent_id: Optional[str] = None,
    ) -> int:
        filters = self._file_filters(
            kb_id, source=source, source_agent_id=source_agent_id
        )
        return int(
            (
                await self._session.scalar(
                    select(func.sum(KbDocument.file_size)).where(*filters)
                )
            )
            or 0
        )

    async def count_files_by_status(
        self,
        kb_id: str,
        status: str,
        *,
        source: str = "all",
        source_agent_id: Optional[str] = None,
    ) -> int:
        filters = self._file_filters(
            kb_id, source=source, source_agent_id=source_agent_id
        )
        filters.append(KbDocument.status == status)
        return int(
            (
                await self._session.scalar(
                    select(func.count(KbDocument.id)).where(*filters)
                )
            )
            or 0
        )

    async def count_files_by_statuses(
        self,
        kb_id: str,
        statuses: Sequence[str],
        *,
        source: str = "all",
        source_agent_id: Optional[str] = None,
    ) -> int:
        filters = self._file_filters(
            kb_id, source=source, source_agent_id=source_agent_id
        )
        filters.append(KbDocument.status.in_(list(statuses)))
        return int(
            (
                await self._session.scalar(
                    select(func.count(KbDocument.id)).where(*filters)
                )
            )
            or 0
        )

    async def list_non_url_ids(self, kb_id: str) -> list[str]:
        result = await self._session.execute(
            select(KbDocument.id).where(
                KbDocument.kb_id == kb_id,
                ~KbDocument.filename.like(URL_DOC_PREFIX, escape="\\"),
            )
        )
        return [row[0] for row in result.all()]

    async def find_pending_documents(
        self, *, limit: int = 10
    ) -> Sequence[tuple[str, str]]:
        """Очередь two-phase upload: pending/processing + stage=uploaded."""
        result = await self._session.execute(
            select(KbDocument.id, KbDocument.kb_id)
            .where(
                KbDocument.status.in_(["pending", "processing"]),
                KbDocument.storage_path.isnot(None),
                KbDocument.processing_stage == "uploaded",
            )
            .order_by(KbDocument.created_at.asc())
            .limit(limit)
        )
        return [(row[0], row[1]) for row in result.all()]
