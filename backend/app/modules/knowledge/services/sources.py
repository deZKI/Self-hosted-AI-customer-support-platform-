"""Сценарии источников KB (URL / files / index): без прямого SQLAlchemy в router."""

from __future__ import annotations

import logging
import os
import shutil
import uuid
from typing import Any, Literal, Optional

from fastapi import BackgroundTasks, HTTPException, Request, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge.entities import (
    FileItem,
    SourcesFileSummary,
    SourcesURLSummary,
    URLItem,
)
from app.modules.knowledge.schemas import (
    FileListResponse,
    FileUploadResponse,
    IndexRebuildRequest,
    IndexRebuildResponse,
    KbIndexStatusResponse,
    SiteCrawlRequest,
    SiteCrawlResponse,
    SourcesSummaryResponse,
    URLCancelResponse,
    URLCreateRequest,
    URLListResponse,
    URLRefetchRequest,
    URLRefetchResponse,
)
from app.core.constants import ALLOWED_EXTENSIONS, MAX_FILES_PER_UPLOAD, MAX_FILE_SIZE
from app.core.logging import safe_error_message
from app.i18n.core import get_localized_document_processing_error
from app.integrations.redis.task_lock import TaskType, task_lock
from app.modules.knowledge.constants import EXT_TO_MIME
from app.modules.knowledge.models import KnowledgeBase
from app.common import normalize_url
from app.modules.knowledge.repositories import DocumentRepository, UrlRepository

logger = logging.getLogger(__name__)


async def kb_document_counts(db: AsyncSession, kb_id: str) -> dict[str, int]:
    """Хелпер счётчиков для тестов и сборки детали KB."""
    repo = DocumentRepository(db)
    return {
        "document_count": await repo.count_in_kb(kb_id),
        "ready_document_count": await repo.count_ready_in_kb(kb_id),
    }


async def _url_documents_by_url_id(
    db: AsyncSession, kb_id: str, url_ids: list[int]
) -> dict[int, Any]:
    """Сопоставление id URL → KbDocument после ingest."""
    if not url_ids:
        return {}

    docs_repo = DocumentRepository(db)
    docs_by_url_id: dict[int, Any] = {}
    doc_filenames = [f"url_{url_id}.txt" for url_id in url_ids]
    for doc in await docs_repo.list_by_filenames(kb_id, doc_filenames):
        if doc.filename.startswith("url_") and doc.filename.endswith(".txt"):
            try:
                docs_by_url_id[int(doc.filename[4:-4])] = doc
            except ValueError:
                continue

    for doc in await docs_repo.list_url_like(kb_id):
        if doc.filename.startswith("url_") and doc.filename.endswith(".txt"):
            try:
                url_id = int(doc.filename[4:-4])
            except ValueError:
                for candidate in url_ids:
                    if candidate not in docs_by_url_id:
                        docs_by_url_id[candidate] = doc
                        break
                continue
            if url_id not in docs_by_url_id:
                docs_by_url_id[url_id] = doc
    return docs_by_url_id


async def build_kb_url_list(
    db: AsyncSession,
    kb_id: str,
    skip: int = 0,
    limit: int = 100,
) -> URLListResponse:
    """Список URL-источников KB с диагностикой fetch/индексации."""
    repo = UrlRepository(db)
    url_sources = list(await repo.list_page(kb_id, skip=skip, limit=limit))
    total = await repo.count_by_kb(kb_id)

    docs_by_url_id = await _url_documents_by_url_id(
        db, kb_id, [u.id for u in url_sources]
    )

    items: list[URLItem] = []
    for url_source in url_sources:
        item = URLItem.model_validate(url_source)
        doc = docs_by_url_id.get(url_source.id)
        if doc is not None:
            item.indexing_status = doc.status
            if doc.status == "error":
                item.indexing_error = doc.error_message
        elif url_source.is_indexed:
            item.indexing_status = "ready"
        else:
            item.indexing_status = "pending"
        if url_source.last_error:
            item.last_error = url_source.last_error
        items.append(item)

    return URLListResponse(
        urls=items, total=total, quota={"used": total, "max": 500}
    )


async def create_kb_urls(
    db: AsyncSession,
    kb_id: str,
    payload: URLCreateRequest,
    background_tasks: BackgroundTasks,
    source_agent_id: Optional[str] = None,
) -> URLListResponse:
    """Создать URL-источники и поставить фоновый fetch для новых."""
    from app.modules.knowledge.models import URLSource
    from app.modules.knowledge.services.url import process_url_refetch

    repo = UrlRepository(db)
    new_url_ids: list[int] = []
    for url_str in payload.urls:
        normalized = normalize_url(url_str)
        exists = await repo.find_by_kb_and_normalized(kb_id, normalized)
        if exists:
            continue
        url_source = URLSource(
            kb_id=kb_id, url=url_str, normalized_url=normalized, status="pending"
        )
        await repo.create_source(url_source, flush=True)
        new_url_ids.append(url_source.id)

    await db.commit()

    listing = await build_kb_url_list(db, kb_id, 0, 100)

    job_id: Optional[str] = None
    auto_fetch_queued = False
    if new_url_ids:
        job_id = f"refetch_{kb_id}_{uuid.uuid4().hex[:8]}"
        acquired, _ = await task_lock.acquire_task(kb_id, TaskType.URL_REFETCH, job_id)
        if acquired:
            background_tasks.add_task(
                process_url_refetch,
                kb_id=kb_id,
                url_ids=new_url_ids,
                force=False,
                job_id=job_id,
                source_agent_id=source_agent_id,
            )
            auto_fetch_queued = True
        else:
            job_id = None

    return URLListResponse(
        urls=listing.urls,
        total=listing.total,
        quota=listing.quota,
        job_id=job_id,
        auto_fetch_queued=auto_fetch_queued,
    )


async def _delete_url_documents(
    db: AsyncSession,
    kb_id: str,
    source_agent_id: Optional[str] = None,
    url_ids: Optional[list[int]] = None,
) -> dict[str, int]:
    """Удалить документы ``url_{id}.txt``, производные от URL KB."""
    from app.integrations.qdrant.service import QdrantKbService

    docs_repo = DocumentRepository(db)
    url_docs = list(
        await docs_repo.list_url_derived(
            kb_id, source_agent_id=source_agent_id, url_ids=url_ids
        )
    )

    counters = {"docs": 0, "chunks": 0, "qdrant": 0, "files": 0}
    if not url_docs:
        return counters

    qdrant = QdrantKbService()
    for doc in url_docs:
        try:
            await qdrant.delete_points_by_doc_id(kb_id, str(doc.id))
            counters["qdrant"] += 1
        except Exception as exc:
            logger.warning(
                "Не удалось удалить точки Qdrant для документа %s: %s",
                doc.id,
                safe_error_message(exc),
            )

    doc_ids = [doc.id for doc in url_docs]
    counters["chunks"] = await docs_repo.delete_chunks_for_docs(doc_ids)

    for doc in url_docs:
        storage_path = getattr(doc, "storage_path", None)
        if storage_path and os.path.exists(storage_path):
            try:
                doc_dir = os.path.dirname(storage_path)
                if doc_dir and os.path.exists(doc_dir):
                    shutil.rmtree(doc_dir)
                    counters["files"] += 1
            except Exception as exc:
                logger.warning(
                    "Не удалось удалить файл документа %s: %s",
                    doc.id,
                    safe_error_message(exc),
                )

    await docs_repo.delete_by_ids(doc_ids)
    counters["docs"] = len(url_docs)
    return counters


async def delete_kb_url(db: AsyncSession, kb_id: str, url_id: int) -> dict[str, Any]:
    """Удалить строку URL *и* производные document/chunks/точки."""
    repo = UrlRepository(db)
    url_source = await repo.get_in_kb(kb_id, url_id)
    if url_source is None:
        raise HTTPException(status_code=404, detail="URL not found")
    await _delete_url_documents(db, kb_id, url_ids=[url_id])
    await repo.delete_source(url_source)
    await db.commit()
    return {"success": True}


async def clear_kb_urls(
    db: AsyncSession,
    kb_id: str,
    source_agent_id: Optional[str] = None,
) -> dict[str, Any]:
    """Очистить URL-источники KB и производные данные."""
    repo = UrlRepository(db)
    deleted_url_count = await repo.count_by_kb(kb_id)

    counters = await _delete_url_documents(
        db, kb_id, source_agent_id=source_agent_id, url_ids=None
    )

    await repo.delete_all_for_kb(kb_id)
    await db.commit()

    return {
        "success": True,
        "message": "All URLs and their knowledge base data cleared successfully",
        "deleted_count": deleted_url_count,
        "deleted_url_count": deleted_url_count,
        "deleted_doc_count": counters["docs"],
        "deleted_chunk_count": counters["chunks"],
        "deleted_qdrant_count": counters["qdrant"],
        "deleted_files_count": counters["files"],
    }


async def list_kb_files(
    db: AsyncSession,
    kb_id: str,
    http_request: Request,
    skip: int = 0,
    limit: int = 100,
    source: Literal["all", "own"] = "all",
    source_agent_id: Optional[str] = None,
) -> FileListResponse:
    """Список загруженных файлов KB (без документов из URL)."""
    repo = DocumentRepository(db)
    docs = list(
        await repo.list_files(
            kb_id,
            skip=skip,
            limit=limit,
            source=source,
            source_agent_id=source_agent_id,
        )
    )
    total = await repo.count_files(
        kb_id, source=source, source_agent_id=source_agent_id
    )

    items: list[FileItem] = []
    for doc in docs:
        doc_status = doc.status
        error_message = None
        error_detail = None
        if doc_status == "error":
            doc_status = "failed"
            error_detail = getattr(doc, "error_message", None) or None
            error_message = get_localized_document_processing_error(
                http_request, error_detail
            )
        items.append(
            FileItem(
                id=str(doc.id),
                filename=doc.filename,
                file_type=getattr(doc, "file_type", "") or "",
                file_size=getattr(doc, "file_size", 0) or 0,
                status=doc_status,
                error_message=error_message,
                error_detail=error_detail,
                processing_stage=getattr(doc, "processing_stage", None),
                created_at=str(doc.created_at) if doc.created_at else "",
            )
        )

    return FileListResponse(
        files=items, total=total, quota={"used": total, "max": 500}
    )


async def upload_kb_files(
    db: AsyncSession,
    kb: KnowledgeBase,
    files: list[UploadFile],
    source_agent_id: Optional[str] = None,
) -> FileUploadResponse:
    """Фаза 1 two-phase upload (#47): байты + строка в очереди."""
    from app.modules.knowledge.services.documents import (
        KbDocumentProcessor,
        sanitise_upload_filename,
    )

    if len(files) > MAX_FILES_PER_UPLOAD:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Max {MAX_FILES_PER_UPLOAD} files per upload",
        )

    kb_id = kb.id
    workspace_id = int(kb.workspace_id)
    processor = KbDocumentProcessor()

    uploaded = 0
    failed = 0
    errors: list[str] = []
    items: list[FileItem] = []

    for upload_file in files[:MAX_FILES_PER_UPLOAD]:
        raw_name = upload_file.filename or "unnamed"
        filename = sanitise_upload_filename(raw_name)
        if not filename:
            failed += 1
            errors.append(f"{raw_name!r}: unusable filename")
            continue
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

        if ext not in ALLOWED_EXTENSIONS:
            failed += 1
            errors.append(f"{filename}: unsupported .{ext}")
            continue

        try:
            content = await upload_file.read()

            if len(content) > MAX_FILE_SIZE:
                failed += 1
                errors.append(f"{filename}: exceeds 20MB limit")
                continue

            if len(content) == 0:
                failed += 1
                errors.append(f"Empty file: {filename} (0 bytes)")
                continue

            doc = await processor.create_document_record(
                workspace_id,
                kb_id,
                filename,
                len(content),
                source_agent_id=source_agent_id,
                db=db,
            )
            storage_path = await processor.save_uploaded_file_async(doc, content, ext)
            object.__setattr__(doc, "storage_path", storage_path)
            object.__setattr__(doc, "file_type", ext)
            object.__setattr__(doc, "status", "processing")
            object.__setattr__(doc, "processing_stage", "uploaded")

            doc_id = str(getattr(doc, "id", ""))

            items.append(
                FileItem(
                    id=doc_id,
                    filename=filename,
                    file_type=EXT_TO_MIME.get(ext, ext),
                    file_size=len(content),
                    status="processing",
                    processing_stage="uploaded",
                    created_at=str(getattr(doc, "created_at", "")),
                )
            )
            uploaded += 1
        except Exception as exc:
            logger.exception(
                "Загрузка файла %s не удалась: %s", filename, safe_error_message(exc)
            )
            failed += 1
            errors.append(f"{filename}: {str(exc)}")

    await db.commit()

    return FileUploadResponse(
        uploaded=uploaded, failed=failed, files=items, errors=errors
    )


async def delete_kb_file(db: AsyncSession, kb_id: str, file_id: str) -> dict[str, Any]:
    from app.modules.knowledge.services.documents import KbDocumentProcessor

    doc = await DocumentRepository(db).get_in_kb(kb_id, file_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="File not found")

    await KbDocumentProcessor().delete_document(kb_id, file_id, db)
    return {"success": True}


async def clear_kb_files(db: AsyncSession, kb_id: str) -> dict[str, Any]:
    """Удалить все загруженные (не URL) документы KB."""
    from app.modules.knowledge.services.documents import KbDocumentProcessor

    doc_ids = await DocumentRepository(db).list_non_url_ids(kb_id)
    processor = KbDocumentProcessor()
    for doc_id in doc_ids:
        try:
            await processor.delete_document(kb_id, doc_id, db)
        except Exception as exc:
            logger.warning(
                "Не удалось удалить документ %s: %s", doc_id, safe_error_message(exc)
            )

    return {
        "success": True,
        "message": "All files cleared successfully",
        "deleted_count": len(doc_ids),
    }


async def refetch_kb_urls(
    db: AsyncSession,
    kb_id: str,
    payload: URLRefetchRequest,
    background_tasks: BackgroundTasks,
    source_agent_id: Optional[str] = None,
) -> URLRefetchResponse:
    """Фоновый refetch URL KB (task lock по kb_id)."""
    from app.modules.knowledge.services.url import process_url_refetch

    job_id = f"refetch_{kb_id}_{uuid.uuid4().hex[:8]}"
    acquired, error = await task_lock.acquire_task(
        kb_id, TaskType.URL_REFETCH, job_id
    )
    if not acquired:
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail=f"Refetch already in progress: {error}",
        )

    background_tasks.add_task(
        process_url_refetch,
        kb_id=kb_id,
        url_ids=payload.url_ids,
        force=payload.force,
        job_id=job_id,
        source_agent_id=source_agent_id,
    )
    return URLRefetchResponse(
        job_id=job_id, status="queued", message="URL refetch queued"
    )


async def cancel_kb_url_tasks(kb_id: str) -> URLCancelResponse:
    """Отменить активные crawl/refetch jobs KB."""
    cancelled_task_ids = await task_lock.cancel_tasks(
        kb_id, {TaskType.URL_CRAWL, TaskType.URL_REFETCH}
    )
    return URLCancelResponse(
        cancelled=len(cancelled_task_ids),
        task_ids=cancelled_task_ids,
        message=f"Cancelled {len(cancelled_task_ids)} task(s)"
        if cancelled_task_ids
        else "No active tasks",
    )


async def crawl_kb_site(
    kb_id: str,
    payload: SiteCrawlRequest,
    source_agent_id: Optional[str] = None,
) -> SiteCrawlResponse:
    """Crawl всего сайта для KB (детали — в url_service)."""
    import asyncio

    from app.modules.knowledge.services.url import process_site_crawl

    job_id = f"crawl_{kb_id}_{uuid.uuid4().hex[:8]}"
    acquired, error = await task_lock.acquire_task(kb_id, TaskType.URL_CRAWL, job_id)
    if not acquired:
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail=f"Crawl already in progress: {error}",
        )

    task = asyncio.create_task(
        process_site_crawl(
            kb_id=kb_id,
            start_url=payload.url,
            max_depth=payload.max_depth,
            max_pages=payload.max_pages,
            job_id=job_id,
            source_agent_id=source_agent_id,
        )
    )
    await task_lock.register_task_handle(kb_id, job_id, task)

    return SiteCrawlResponse(
        job_id=job_id,
        status="queued",
        discovered=0,
        created=0,
        message="Site crawl queued",
    )


async def discover_urls_for_site(
    url: str,
    max_depth: int = 1,
    max_pages: int = 10,
) -> dict[str, Any]:
    """Найти подстраницы без индексации."""
    from app.integrations.crawler.crawler import SiteCrawler
    from app.integrations.crawler.url_safety import validate_url_safe

    safe, reason = validate_url_safe(url)
    if not safe:
        raise HTTPException(status_code=400, detail=f"Unsafe URL: {reason}")

    results = await SiteCrawler().crawl_site(
        url, max_depth=max_depth, max_pages=max_pages
    )
    discovered_urls = [r.url for r in results if r.url and not r.error]
    return {
        "discovered": len(results),
        "urls": discovered_urls,
        "message": f"Discovered {len(discovered_urls)} URLs",
    }


async def rebuild_kb_index(
    kb_id: str,
    payload: IndexRebuildRequest,
    background_tasks: BackgroundTasks,
    source_agent_id: Optional[str] = None,
) -> IndexRebuildResponse:
    """Поставить полную пересборку индекса KB."""
    from app.modules.knowledge.services.url import process_index_rebuild

    job_id = f"rebuild_{kb_id}_{uuid.uuid4().hex[:8]}"
    acquired, error = await task_lock.acquire_task(
        kb_id, TaskType.INDEX_REBUILD, job_id
    )
    if not acquired:
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail=f"Index rebuild already in progress: {error}",
        )

    background_tasks.add_task(
        process_index_rebuild,
        kb_id=kb_id,
        force=payload.force,
        job_id=job_id,
        source_agent_id=source_agent_id,
    )
    return IndexRebuildResponse(
        job_id=job_id, status="queued", message="Index rebuild queued"
    )


def kb_task_status(kb_id: str) -> tuple[str, Optional[str]]:
    """Статус KB и id активной job из task lock."""
    is_rebuilding = task_lock.is_task_running(kb_id, TaskType.INDEX_REBUILD)
    is_crawling = task_lock.is_task_running(kb_id, TaskType.URL_CRAWL)
    is_refetching = task_lock.is_task_running(kb_id, TaskType.URL_REFETCH)

    if is_rebuilding:
        state = "rebuilding"
    elif is_crawling or is_refetching:
        state = "indexing"
    else:
        state = "idle"

    job_id = None
    for task_id, task_info in task_lock.get_active_tasks(kb_id).items():
        if not isinstance(task_info, dict):
            continue
        if task_info.get("type") in [
            TaskType.INDEX_REBUILD.value,
            TaskType.URL_CRAWL.value,
            TaskType.URL_REFETCH.value,
        ]:
            job_id = task_id
            break
    return state, job_id


async def build_kb_sources_summary(
    db: AsyncSession, kb_id: str
) -> SourcesSummaryResponse:
    """Счётчики URL и файлов для одной KB."""
    url_repo = UrlRepository(db)
    doc_repo = DocumentRepository(db)

    url_total = await url_repo.count_by_kb(kb_id)
    url_indexed = await url_repo.count_indexed(kb_id)
    url_size_bytes = await url_repo.sum_success_content_length(kb_id)

    file_total = await doc_repo.count_files(kb_id)
    file_ready = await doc_repo.count_files_by_status(kb_id, "ready")
    file_processing = await doc_repo.count_files_by_statuses(
        kb_id, ["pending", "processing"]
    )
    file_size_bytes = await doc_repo.sum_file_sizes(kb_id)

    url_pending = url_total - url_indexed
    return SourcesSummaryResponse(
        urls=SourcesURLSummary(
            total=url_total,
            indexed=url_indexed,
            pending=url_pending,
            total_size_kb=round(url_size_bytes / 1024, 2),
        ),
        files=SourcesFileSummary(
            total=file_total,
            ready=file_ready,
            processing=file_processing,
            total_size_kb=round(file_size_bytes / 1024, 2),
        ),
        has_pending=url_pending > 0 or file_processing > 0,
    )


async def index_status_response(kb_id: str) -> KbIndexStatusResponse:
    state, job_id = kb_task_status(kb_id)
    return KbIndexStatusResponse(
        kb_id=kb_id, job_id=job_id, status=state, result=None
    )
