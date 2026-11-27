"""Репозиторий URLSource / связанных KbDocument: без commit/rollback."""

from __future__ import annotations

from typing import Optional, Sequence

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge.models import KbChunk, KbDocument, KnowledgeBase, URLSource


def url_document_filename(url_id: int) -> str:
    return f"url_{url_id}.txt"


class UrlRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, entity: object) -> None:
        self._session.add(entity)

    async def flush(self) -> None:
        await self._session.flush()

    async def refresh(self, entity: object) -> None:
        await self._session.refresh(entity)

    async def delete_entity(self, entity: object) -> None:
        await self._session.delete(entity)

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

    async def find_by_kb_and_normalized(
        self, kb_id: str, normalized_url: str
    ) -> Optional[URLSource]:
        return await self._session.scalar(
            select(URLSource).where(
                URLSource.kb_id == kb_id,
                URLSource.normalized_url == normalized_url,
            )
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
        await self._session.execute(delete(KbChunk).where(KbChunk.doc_id == doc_id))
