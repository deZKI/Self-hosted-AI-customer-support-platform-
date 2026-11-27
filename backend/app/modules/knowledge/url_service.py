"""Сервис URL-источников знаний.

В этом модуле всё ключируется по ``kb_id``: URL-источник принадлежит
базе знаний; KB существует и без привязанного агента. Агенты здесь только
provenance (``source_agent_id`` у производного ``KbDocument``), не ключ области.
"""

import asyncio
import logging

from app.core.logging import safe_error_message
from typing import List, Optional
from sqlalchemy import select, delete
from sqlalchemy.exc import IntegrityError
from app.modules.knowledge.models import URLSource, normalize_url
import app.core.database as database

logger = logging.getLogger(__name__)

# ========== Хелперы diffed refetch (#47) ==========

def url_document_filename(url_id: int) -> str:
    """Единственное имя документа, производного от строки URL."""
    return f"url_{url_id}.txt"

async def _url_document(session, kb_id: str, url_id: int):
    """Последний документ от этой строки URL (None, если не индексировали)."""
    from app.modules.knowledge.models import KbDocument

    return (
        await session.execute(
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

async def _drop_stale_url_documents(
    session, kb_id: str, url_id: int, *, keep_doc_id: str
) -> int:
    """Удалить все старые документы (chunks + векторы) для этой строки URL.

    Изменённая страница «заменяет chunks», а не копится при каждом refetch:
    иначе ежедневный refetch 300 страниц даёт полный дубликат в collection каждый день.
    """
    from app.modules.knowledge.models import KbChunk, KbDocument
    from app.integrations.qdrant.service import QdrantKbService

    stale = list(
        (
            await session.execute(
                select(KbDocument).where(
                    KbDocument.kb_id == kb_id,
                    KbDocument.filename == url_document_filename(url_id),
                    KbDocument.id != keep_doc_id,
                )
            )
        )
        .scalars()
        .all()
    )
    if not stale:
        return 0

    qdrant = QdrantKbService()
    for doc in stale:
        try:
            await qdrant.delete_points_by_doc_id(kb_id, str(doc.id))
        except Exception as exc:  # строку всё равно удаляем; лог, без raise
            logger.warning(
                "[URL Refetch] Не удалось удалить векторы устаревшего документа %s: %s",
                doc.id,
                safe_error_message(exc),
            )
        await session.execute(delete(KbChunk).where(KbChunk.doc_id == doc.id))
        await session.delete(doc)
    return len(stale)

# ========== Фоновые задачи обработки ==========

async def process_url_refetch(
    *,
    kb_id: str,
    url_ids: Optional[List[int]],
    force: bool,
    job_id: str,
    source_agent_id: Optional[str] = None,
    release_lock: bool = True,
    parent_job_id: Optional[str] = None,
) -> None:
    """Фон: refetch URL и индексация в KB.

    Args:
        kb_id: KB-владелец строк URL (и task lock).
        url_ids: id URL для refetch; None/пусто — все.
        force: refetch даже при неизменном hash содержимого.
        job_id: id задачи для lock/release.
        source_agent_id: provenance ingest в ``KbDocument.source_agent_id``;
            ``None`` для ingest со страницы KB без агента.
        release_lock: снять task lock по завершении; False при вложенном вызове.
        parent_job_id: родительская job для проверки отмены (напр. из ``process_site_crawl``).
    """
    from app.integrations.redis.task_lock import task_lock
    from app.integrations.crawler.crawler import SiteCrawler
    from app.modules.knowledge.document_processor import KbDocumentProcessor
    from app.integrations.crawler.url_safety import validate_url_safe

    logger.info(
        "[URL Refetch] Запуск задачи %s для KB %s",
        job_id,
        kb_id,
        extra={"event": "knowledge.url_refetch.started", "job_id": job_id, "kb_id": kb_id},
    )

    def _is_cancelled() -> bool:
        """Проверить отмену этой job или родительской."""
        if task_lock.is_cancelled(kb_id, job_id):
            return True
        if parent_job_id and task_lock.is_cancelled(kb_id, parent_job_id):
            return True
        return False

    try:
        # Отмена до старта
        if _is_cancelled():
            logger.info(
                "[URL Refetch] Задача %s отменена до старта",
                job_id,
                extra={"event": "knowledge.url_refetch.cancelled", "job_id": job_id, "kb_id": kb_id},
            )
            return

        async with database.AsyncSessionLocal() as session:
            from app.modules.knowledge.models import KnowledgeBase

            kb_result = await session.execute(
                select(KnowledgeBase).where(KnowledgeBase.id == kb_id)
            )
            kb = kb_result.scalar_one_or_none()
            if not kb:
                logger.error(
                    "[URL Refetch] KB %s не найдена",
                    kb_id,
                    extra={"event": "knowledge.url_refetch.failed", "job_id": job_id, "kb_id": kb_id, "error_code": "kb_not_found"},
                )
                return

            workspace_id = int(kb.workspace_id)

            # Запрос URL для обработки
            query = select(URLSource).where(
                URLSource.kb_id == kb_id,
                URLSource.status.in_(["pending", "success", "failed"]),
            )
            if url_ids:
                query = query.where(URLSource.id.in_(url_ids))

            result = await session.execute(query)
            urls_to_process = result.scalars().all()

            logger.info(
                "[URL Refetch] Обработка %s URL",
                len(urls_to_process),
                extra={"event": "knowledge.url_refetch.processing", "job_id": job_id, "kb_id": kb_id, "results_count": len(urls_to_process)},
            )

            crawler = SiteCrawler()
            processor = KbDocumentProcessor()

            for url_source in urls_to_process:
                # Отмена в начале каждой итерации
                if _is_cancelled():
                    logger.info(
                        "[URL Refetch] Задача %s отменена, остановка",
                        job_id,
                        extra={"event": "knowledge.url_refetch.cancelled", "job_id": job_id, "kb_id": kb_id},
                    )
                    return

                url = url_source.url
                url_id = url_source.id

                # Проверка безопасности URL
                safe, reason = validate_url_safe(url)
                if not safe:
                    logger.warning(
                        "[URL Refetch] Небезопасный URL пропущен: %s — %s",
                        url,
                        reason,
                    )
                    url_source.status = "failed"
                    url_source.last_error = f"URL safety check failed: {reason}"
                    await session.commit()
                    continue

                # Статус fetching
                from datetime import datetime, timezone
                from app.modules.knowledge.models import KbDocument, compute_item_hash

                try:
                    # Commit внутри try намеренно: сбой раньше уходил во внешний
                    # handler и оставлял строку в «fetching» с last_error NULL —
                    # ни catch-all, ни периодический проход её не ретраят.
                    url_source.status = "fetching"
                    url_source.last_fetch_at = datetime.now(timezone.utc)
                    await session.commit()

                    # Загрузка содержимого URL
                    page_result = await crawler.crawl_single_page(url)

                    if page_result.error:
                        logger.warning(
                            "[URL Refetch] Не удалось загрузить %s: %s",
                            url,
                            page_result.error,
                        )
                        url_source.status = "failed"
                        url_source.last_error = page_result.error
                        url_source.is_indexed = False
                        await session.commit()
                        continue

                    # #47 diffed refetch: ключ по *нормализованному* тексту,
                    # который реально проиндексирован, а не по сырому ответу crawler.
                    # Без изменений — только `last_fetched_at`, без parse/chunk/embed.
                    from app.modules.knowledge.models import compute_content_hash

                    content_hash = compute_content_hash(page_result.content or "")
                    item_hash = compute_item_hash(page_result.content or "")
                    previous_doc = await _url_document(session, kb_id, url_id)
                    unchanged = (
                        not force
                        and previous_doc is not None
                        and getattr(previous_doc, "status", None) == "ready"
                        and getattr(previous_doc, "item_hash", None) == item_hash
                    )
                    if unchanged:
                        logger.debug(
                            "[URL Refetch] Содержимое не изменилось для %s, пропуск эмбеддинга",
                            url,
                        )
                        url_source.status = "success"
                        url_source.last_fetch_at = datetime.now(timezone.utc)
                        url_source.is_indexed = True
                        url_source.last_error = None
                        await session.commit()
                        continue

                    # Обновить URLSource загруженным контентом
                    url_source.title = page_result.title
                    url_source.content = page_result.content
                    url_source.content_hash = content_hash
                    url_source.status = "success"
                    url_source.fetch_metadata = {
                        "status_code": (page_result.metadata or {}).get("status_code"),
                        "final_url": page_result.url,
                    }
                    await session.commit()

                    # Отмена перед индексацией
                    if _is_cancelled():
                        logger.info(
                            "[URL Refetch] Задача %s отменена перед индексацией %s",
                            job_id,
                            url,
                            extra={"event": "knowledge.url_refetch.cancelled", "job_id": job_id, "kb_id": kb_id},
                        )
                        return

                    # Индекс в KB: виртуальный документ для контента URL
                    # через существующий pipeline обработки документов
                    doc = await processor.create_document_record(
                        workspace_id,
                        kb_id,
                        filename=url_document_filename(url_id),
                        file_size=len(page_result.content or ""),
                        source_agent_id=source_agent_id,
                        db=session,
                    )
                    # Контент на диск для pipeline
                    doc_content = page_result.content or ""
                    doc_content_bytes = doc_content.encode("utf-8")
                    storage_path = processor.save_uploaded_file(
                        doc, doc_content_bytes, ".txt"
                    )
                    object.__setattr__(doc, "storage_path", storage_path)
                    object.__setattr__(doc, "file_type", "txt")
                    # Метаданные URL для отображения в retrieval
                    object.__setattr__(doc, "metadata_json", {
                        "source_type": "url",
                        "source_url": url,
                        "source_title": page_result.title,
                    })
                    await session.commit()

                    # item_hash до индексации: сбой mid-embed не оставит
                    # «текст есть, hash NULL» и вечный re-embed.
                    object.__setattr__(doc, "item_hash", item_hash)
                    await session.commit()

                    # Обработка документа (chunk, embed, upsert в Qdrant)
                    await processor.process_document(str(doc.id), kb_id)

                    # Commit, чтобы увидеть изменения из отдельной сессии
                    # process_document; иначе identity map отдаст устаревшие данные.
                    await session.commit()

                    # Повторно прочитать статус (process_document ловит ошибки и ставит error).
                    # `populate_existing` обязателен: при expire_on_commit=False identity map
                    # иначе вернёт строку до записи из сессии process_document —
                    # status=pending и is_indexed=False у всех URL.
                    doc_result = await session.execute(
                        select(KbDocument)
                        .where(KbDocument.id == doc.id, KbDocument.kb_id == kb_id)
                        .execution_options(populate_existing=True)
                    )
                    updated_doc = doc_result.scalar_one_or_none()

                    # is_indexed только при успешной обработке документа
                    if updated_doc and getattr(updated_doc, "status", None) == "ready":
                        url_source.is_indexed = True
                        # Новая версия страницы заменяет chunks: старые векторы
                        # удалены до появления новых — retrieval не смешивает версии.
                        await _drop_stale_url_documents(
                            session, kb_id, url_id, keep_doc_id=str(doc.id)
                        )
                    else:
                        url_source.is_indexed = False
                        logger.warning(
                            "[URL Refetch] Обработка документа не завершилась успешно для %s, status=%s",
                            url,
                            getattr(updated_doc, "status", "N/A") if updated_doc else "not_found",
                        )
                    await session.commit()

                    logger.debug(
                        "[URL Refetch] Проиндексирован URL %s, документ %s",
                        url,
                        doc.id,
                    )

                except Exception as e:
                    logger.exception(
                        "[URL Refetch] Ошибка обработки %s: %s",
                        url,
                        safe_error_message(e),
                    )
                    url_source.status = "failed"
                    url_source.last_error = str(e)[:500]
                    url_source.is_indexed = False
                    await session.commit()

            logger.info(
                "[URL Refetch] Задача %s завершена",
                job_id,
                extra={"event": "knowledge.url_refetch.completed", "job_id": job_id, "kb_id": kb_id},
            )

    except asyncio.CancelledError:
        logger.info(
            "[URL Refetch] Задача %s отменена через asyncio",
            job_id,
            extra={"event": "knowledge.url_refetch.cancelled", "job_id": job_id, "kb_id": kb_id},
        )
        raise
    except Exception as e:
        logger.exception(
            "[URL Refetch] Задача %s завершилась ошибкой: %s",
            job_id,
            safe_error_message(e),
            extra={"event": "knowledge.url_refetch.failed", "job_id": job_id, "kb_id": kb_id},
        )
    finally:
        if release_lock:
            await task_lock.release_task(kb_id, job_id)

async def _store_crawl_error(
    session,
    kb_id: str,
    start_url: str,
    error_msg: str,
) -> None:
    """Сохранить ошибку crawl в URLSource для отображения во фронте.

    Upsert: при том же normalized URL — обновить `last_error`, иначе новая строка.
    """
    import sqlalchemy as sa

    normalized = normalize_url(start_url)
    existing = (
        await session.execute(
            sa.select(URLSource).where(
                URLSource.kb_id == kb_id,
                URLSource.normalized_url == normalized,
            )
        )
    ).scalar_one_or_none()

    if existing:
        existing.status = "failed"
        existing.last_error = error_msg
    else:
        url_source = URLSource(
            kb_id=kb_id,
            url=start_url,
            normalized_url=normalized,
            status="failed",
            last_error=error_msg,
        )
        session.add(url_source)

async def process_site_crawl(
    kb_id: str,
    start_url: str,
    max_depth: int,
    max_pages: int,
    job_id: str,
    source_agent_id: Optional[str] = None,
):
    """Фон: crawl сайта и индексация страниц в одну KB.

    Args:
        kb_id: KB-владелец crawl (и task lock).
        start_url: Стартовый URL.
        max_depth: Максимальная глубина.
        max_pages: Максимум страниц.
        job_id: id задачи.
        source_agent_id: provenance для производных документов.
    """
    from app.integrations.redis.task_lock import task_lock
    from app.integrations.crawler.crawler import SiteCrawler
    from app.integrations.crawler.url_safety import validate_url_safe

    logger.info(
        "[Site Crawl] Запуск задачи %s для KB %s, url=%s",
        job_id,
        kb_id,
        start_url,
        extra={"event": "knowledge.site_crawl.started", "job_id": job_id, "kb_id": kb_id},
    )

    try:
        # Отмена до старта
        if task_lock.is_cancelled(kb_id, job_id):
            logger.info(
                "[Site Crawl] Задача %s отменена до старта",
                job_id,
                extra={"event": "knowledge.site_crawl.cancelled", "job_id": job_id, "kb_id": kb_id},
            )
            return

        # Валидация стартового URL
        safe, reason = validate_url_safe(start_url)
        if not safe:
            logger.error(
                "[Site Crawl] Небезопасный стартовый URL: %s — %s",
                start_url,
                reason,
                extra={"event": "knowledge.site_crawl.failed", "job_id": job_id, "kb_id": kb_id, "error_code": "unsafe_url"},
            )
            async with database.AsyncSessionLocal() as session:
                await _store_crawl_error(
                    session, kb_id, start_url,
                    f"URL safety check failed: {reason}",
                )
                await session.commit()
            return

        # Отмена до crawl
        if task_lock.is_cancelled(kb_id, job_id):
            logger.info(
                "[Site Crawl] Задача %s отменена до обхода",
                job_id,
                extra={"event": "knowledge.site_crawl.cancelled", "job_id": job_id, "kb_id": kb_id},
            )
            return

        crawler = SiteCrawler()
        results = await crawler.crawl_site(
            start_url,
            max_depth=max_depth,
            max_pages=max_pages,
            should_cancel=lambda: task_lock.is_cancelled(kb_id, job_id),
        )

        # Отмена после crawl
        if task_lock.is_cancelled(kb_id, job_id):
            logger.info(
                "[Site Crawl] Задача %s отменена после обхода",
                job_id,
                extra={"event": "knowledge.site_crawl.cancelled", "job_id": job_id, "kb_id": kb_id},
            )
            return

        logger.info(
            "[Site Crawl] Обнаружено %s страниц с %s",
            len(results),
            start_url,
            extra={"event": "knowledge.site_crawl.discovered", "job_id": job_id, "kb_id": kb_id, "results_count": len(results)},
        )

        # Только страницы с контентом
        valid_pages = [p for p in results if not p.error and p.url]

        # Dedupe по normalized URL — иначе UNIQUE.
        # При autoflush=False pending INSERT не видны SELECT — дубликаты в batch.
        seen_norms: set[str] = set()
        deduped_pages = []
        for page in valid_pages:
            norm = normalize_url(page.url)
            if norm not in seen_norms:
                seen_norms.add(norm)
                deduped_pages.append(page)
        valid_pages = deduped_pages

        # Создать URLSource для найденных страниц
        async with database.AsyncSessionLocal() as session:
            created_count = 0
            for page in valid_pages:
                # Отмена при создании записей URL
                if task_lock.is_cancelled(kb_id, job_id):
                    logger.info(
                        "[Site Crawl] Задача %s отменена при создании URL",
                        job_id,
                        extra={"event": "knowledge.site_crawl.cancelled", "job_id": job_id, "kb_id": kb_id},
                    )
                    # Закоммитить уже созданные записи
                    try:
                        await session.commit()
                    except IntegrityError:
                        await session.rollback()
                    return

                normalized = normalize_url(page.url)
                exists = await session.scalar(
                    select(URLSource).where(
                        URLSource.kb_id == kb_id,
                        URLSource.normalized_url == normalized,
                    )
                )
                if exists:
                    continue

                url_source = URLSource(
                    kb_id=kb_id,
                    url=page.url,
                    normalized_url=normalized,
                    status="pending",
                    title=page.title,
                )
                session.add(url_source)
                created_count += 1

            # Нет страниц — сохранить ошибку для UI
            if created_count == 0:
                error_msg = (
                    f"No pages discovered from {start_url}. "
                    f"Crawl returned {len(results)} results "
                    f"({len(valid_pages)} valid). "
                    f"The site may have no sub-links or the start page may be unreachable."
                )
                await _store_crawl_error(session, kb_id, start_url, error_msg)

            # Commit с подстраховкой IntegrityError (гонки)
            try:
                await session.commit()
            except IntegrityError as e:
                await session.rollback()
                logger.warning(
                    "[Site Crawl] IntegrityError при commit (дубликаты URL, некритично): %s",
                    safe_error_message(e),
                )
                # Дубликаты пропущены — crawl всё равно успешен
            logger.info(
                "[Site Crawl] Создано %s записей URL",
                created_count,
                extra={"event": "knowledge.site_crawl.urls_created", "job_id": job_id, "kb_id": kb_id, "results_count": created_count},
            )

        # Отмена перед индексацией
        if task_lock.is_cancelled(kb_id, job_id):
            logger.info(
                "[Site Crawl] Задача %s отменена перед индексацией",
                job_id,
                extra={"event": "knowledge.site_crawl.cancelled", "job_id": job_id, "kb_id": kb_id},
            )
            return

        # Refetch для индексации (только если есть страницы)
        if valid_pages:
            await process_url_refetch(
                kb_id=kb_id,
                url_ids=None,
                force=False,
                job_id=f"{job_id}_refetch",
                source_agent_id=source_agent_id,
                release_lock=False,
                parent_job_id=job_id,
            )

        logger.info(
            "[Site Crawl] Задача %s завершена",
            job_id,
            extra={"event": "knowledge.site_crawl.completed", "job_id": job_id, "kb_id": kb_id},
        )

    except asyncio.CancelledError:
        logger.info(
            "[Site Crawl] Задача %s отменена через asyncio",
            job_id,
            extra={"event": "knowledge.site_crawl.cancelled", "job_id": job_id, "kb_id": kb_id},
        )
        raise
    except Exception as e:
        logger.exception(
            "[Site Crawl] Задача %s завершилась ошибкой: %s",
            job_id,
            safe_error_message(e),
            extra={"event": "knowledge.site_crawl.failed", "job_id": job_id, "kb_id": kb_id},
        )
        try:
            async with database.AsyncSessionLocal() as session:
                await _store_crawl_error(
                    session, kb_id, start_url,
                    f"Site crawl failed: {str(e)[:500]}",
                )
                await session.commit()
        except Exception:
            logger.exception(
                "[Site Crawl] Не удалось сохранить ошибку для задачи %s",
                job_id,
            )
    finally:
        await task_lock.release_task(kb_id, job_id)

async def process_index_rebuild(
    kb_id: str,
    force: bool,
    job_id: str,
    source_agent_id: Optional[str] = None,
):
    """Фон: пересборка индекса одной KB.

    Args:
        kb_id: KB для rebuild.
        force: принудительно (очистить существующий индекс).
        job_id: id задачи.
        source_agent_id: provenance для производных документов.
    """
    from app.integrations.redis.task_lock import task_lock
    from app.integrations.qdrant.service import QdrantKbService, get_embedding_dimension

    logger.info(
        "[Index Rebuild] Запуск задачи %s для KB %s",
        job_id,
        kb_id,
        extra={"event": "knowledge.index_rebuild.started", "job_id": job_id, "kb_id": kb_id},
    )

    try:
        async with database.AsyncSessionLocal() as session:
            from app.modules.knowledge.models import KnowledgeBase

            kb_row = (
                await session.execute(
                    select(KnowledgeBase).where(KnowledgeBase.id == kb_id)
                )
            ).scalar_one_or_none()
            if kb_row is None:
                logger.error(
                    "[Index Rebuild] KB %s не найдена",
                    kb_id,
                    extra={"event": "knowledge.index_rebuild.failed", "job_id": job_id, "kb_id": kb_id, "error_code": "kb_not_found"},
                )
                return

            # force=True — очистить Qdrant
            if force:
                logger.info(
                    "[Index Rebuild] Очистка существующего индекса KB %s",
                    kb_id,
                )
                dimension = (
                    int(kb_row.embedding_dimension)
                    if getattr(kb_row, "embedding_dimension", None)
                    else get_embedding_dimension(
                        str(getattr(kb_row, "embedding_model", "") or "")
                    )
                )
                qdrant = QdrantKbService()
                await qdrant.delete_collection(kb_id)
                await qdrant.ensure_collection(kb_id, dimension)

                # Сброс is_indexed у всех URL
                result = await session.execute(
                    select(URLSource).where(URLSource.kb_id == kb_id)
                )
                for url_source in result.scalars():
                    url_source.is_indexed = False
                await session.commit()

        # Refetch для переиндексации всех URL
        await process_url_refetch(
            kb_id=kb_id,
            url_ids=None,
            force=True,
            job_id=f"{job_id}_refetch",
            source_agent_id=source_agent_id,
            release_lock=False,
        )

        logger.info(
            "[Index Rebuild] Задача %s завершена",
            job_id,
            extra={"event": "knowledge.index_rebuild.completed", "job_id": job_id, "kb_id": kb_id},
        )

    except Exception as e:
        logger.exception(
            "[Index Rebuild] Задача %s завершилась ошибкой: %s",
            job_id,
            safe_error_message(e),
            extra={"event": "knowledge.index_rebuild.failed", "job_id": job_id, "kb_id": kb_id},
        )
    finally:
        await task_lock.release_task(kb_id, job_id)

async def repair_url_indexed_status(kb_id: str) -> dict:
    """Починить is_indexed у URL по соответствующему KbDocument.

    Исправляет success + is_indexed=False из-за изоляции сессий в process_url_refetch.
    Для каждой такой строки ищет KbDocument ``url_{url_id}.txt`` и ставит is_indexed=True при ``ready``.

    Args:
        kb_id: KB, чьи URL-строки чинятся

    Returns:
        Статистика: ``{"fixed", "already_correct", "errors"}``
    """
    from app.modules.knowledge.models import KbDocument

    async with database.AsyncSessionLocal() as session:
        # URL success, но is_indexed=False
        stmt = select(URLSource).where(
            URLSource.kb_id == kb_id,
            URLSource.status == "success",
            URLSource.is_indexed == False,
        )
        result = await session.execute(stmt)
        urls_to_fix = result.scalars().all()

        fixed = 0
        errors = 0
        already_correct = 0

        for url_source in urls_to_fix:
            try:
                # Соответствующий KbDocument (filename=url_{url_id}.txt)
                doc_filename = f"url_{url_source.id}.txt"
                doc_stmt = select(KbDocument).where(
                    KbDocument.filename == doc_filename,
                    KbDocument.kb_id == kb_id,
                )
                doc_result = await session.execute(doc_stmt)
                doc = doc_result.scalar_one_or_none()

                if doc and getattr(doc, "status", None) == "ready":
                    url_source.is_indexed = True
                    fixed += 1
                    logger.debug("[Repair] Исправлен URL %s: is_indexed=True", url_source.id)
                elif doc and getattr(doc, "status", None) == "error":
                    # Обработка failed — is_indexed=False
                    errors += 1
                    logger.warning(
                        "[Repair] URL %s: документ в статусе error, is_indexed=False",
                        url_source.id,
                    )
                elif not doc:
                    # Документа нет — для success URL не ожидается
                    errors += 1
                    logger.warning(
                        "[Repair] KbDocument не найден для URL %s (filename=%s)",
                        url_source.id,
                        doc_filename,
                    )
                else:
                    # Документ есть, но ещё не ready
                    logger.debug(
                        "[Repair] URL %s: документ status=%s, is_indexed=False",
                        url_source.id,
                        doc.status,
                    )

            except Exception as e:
                errors += 1
                logger.exception(
                    "[Repair] Ошибка исправления URL %s: %s",
                    url_source.id,
                    safe_error_message(e),
                )

        await session.commit()

        # Уже корректно проиндексированные URL (для статистики)
        correct_stmt = select(URLSource).where(
            URLSource.kb_id == kb_id,
            URLSource.status == "success",
            URLSource.is_indexed == True,
        )
        correct_result = await session.execute(correct_stmt)
        already_correct = len(list(correct_result.scalars().all()))

        logger.info(
            "[Repair] KB %s: исправлено=%s, уже корректно=%s, ошибок=%s",
            kb_id,
            fixed,
            already_correct,
            errors,
            extra={"event": "knowledge.url_repair.completed", "kb_id": kb_id, "results_count": fixed},
        )

        return {
            "fixed": fixed,
            "already_correct": already_correct,
            "errors": errors,
        }
