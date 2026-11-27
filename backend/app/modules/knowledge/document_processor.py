"""Обработчик загрузок в KB: сохранение, фон (parse→chunk→embed→Qdrant), удаление, прогресс.

Конфиг эмбеддингов (провайдер/модель/base URL/зашифрованный ключ) принадлежит KB;
после отвязки KB от агента колонки эмбеддинга на стороне агента здесь не читаются.
"""

import asyncio
import contextlib
import logging

from app.core.logging import safe_error_message
import os
import uuid
from pathlib import Path
from typing import cast

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

import app.core.database as database
from app.core.encryption import decrypt_api_key
from app.modules.knowledge.models import KbChunk, KbDocument, KnowledgeBase
from app.integrations.embeddings.document_parser import DocumentParser, INVALID_TEXT_EMPTY_MESSAGE
from app.integrations.qdrant.service import QdrantKbService
from app.modules.webhooks.service import enqueue_webhook_for_agent_id

logger = logging.getLogger(__name__)

# Корень загрузок: по умолчанию /app/data/kb_uploads; для тестов — через env
UPLOAD_ROOT = Path(os.environ.get("KB_UPLOAD_ROOT", "/app/data/kb_uploads"))

PROCESSING_ERROR_MESSAGE_MAX_LENGTH = 500
PROCESSING_ERROR_MESSAGE_FALLBACK = "DOCUMENT_PROCESSING_FAILED"

MAX_UPLOAD_FILENAME_LENGTH = 200
WINDOWS_RESERVED_BASENAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

def sanitise_upload_filename(name: str) -> str:
    """Единственное допустимое имя файла для строки БД и файловой системы.

    Убирает управляющие символы (включая NUL), нейтрализует разделители путей,
    префиксует Windows device-имена (``CON``, ``COM1``, ...) символом ``_``,
    схлопывает пробелы, сохраняет расширение и ограничивает длину
    ``MAX_UPLOAD_FILENAME_LENGTH``. ``""``, если ничего пригодного не осталось —
    эндпоинт загрузки кладёт это в ``errors[]`` по файлу.
    """
    cleaned = "".join(
        "_" if ch in "/\\" else ch for ch in str(name or "") if ch.isprintable()
    )
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return ""

    if "." in cleaned:
        stem, _, suffix = cleaned.rpartition(".")
        ext = f".{suffix}" if suffix else ""
    else:
        stem, ext = cleaned, ""

    if stem.strip(" .").upper() in WINDOWS_RESERVED_BASENAMES:
        stem = f"_{stem}"

    return f"{stem[: max(MAX_UPLOAD_FILENAME_LENGTH - len(ext), 0)]}{ext}"

def _format_processing_error_message(exc: Exception) -> str:
    """Ограниченная техническая причина для сохранения (без локализации)."""
    raw_message = str(exc).strip() or type(exc).__name__
    safe_message = "".join(ch if ch.isprintable() else " " for ch in raw_message)
    safe_message = " ".join(safe_message.split())
    if not safe_message:
        safe_message = PROCESSING_ERROR_MESSAGE_FALLBACK
    return safe_message[:PROCESSING_ERROR_MESSAGE_MAX_LENGTH]

def get_embedding_api_key(kb: KnowledgeBase | None) -> str | None:
    """Расшифрованный API-ключ эмбеддинга из KB-владельца.

    Единственный резолвер ключа в кодовой базе: ключ идёт с KB, без ветвления по
    провайдеру и без аргумента agent. У агентов больше нет embedding-credentials.
    """
    return decrypt_api_key(getattr(kb, "embedding_api_key", None)) or None

class KbDocumentProcessor:
    def __init__(self):
        self.parser = DocumentParser()
        self.qdrant = QdrantKbService()

    def _ensure_upload_dir(self, workspace_id: int | str, kb_id: str, doc_id: str) -> Path:
        d = UPLOAD_ROOT / str(workspace_id) / kb_id / doc_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    async def create_document_record(
        self,
        workspace_id: int,
        kb_id: str,
        filename: str,
        file_size: int,
        *,
        source_agent_id: str | None,
        db: AsyncSession,
    ) -> KbDocument:
        """Создать запись pending (из эндпоинта до фоновой обработки).

        Помечает источник ingest-агента, чтобы на общей KB работали фильтры
        по агенту (URL clear-all, `files:list?source=own`).
        """
        if not workspace_id:
            raise ValueError("workspace_id required")
        doc = KbDocument(
            kb_id=kb_id,
            filename=filename,
            file_size=file_size,
            source_agent_id=source_agent_id,
            status="pending",
        )
        db.add(doc)
        await db.flush()
        # Transient-подсказка (не колонка): путь с workspace без лишнего round-trip
        object.__setattr__(doc, "_workspace_id", workspace_id)
        return doc

    def save_uploaded_file(self, doc: KbDocument, content: bytes, ext: str) -> str:
        """Сохранить байты в ``UPLOAD_ROOT/<workspace_id>/<kb_id>/<doc_id>/<filename>``."""
        workspace_id = getattr(doc, "_workspace_id", None)
        if workspace_id is None:
            raise ValueError(
                "document record is missing its workspace scope; "
                "create it through create_document_record"
            )
        kb_id = str(getattr(doc, "kb_id", ""))
        doc_id = str(getattr(doc, "id", ""))
        filename = str(getattr(doc, "filename", ""))
        d = self._ensure_upload_dir(workspace_id, kb_id, doc_id)
        # Эндпоинт уже санитизировал имя; повтор — защита для записей из других путей
        safe_name = sanitise_upload_filename(filename) or "unnamed"
        path = d / safe_name
        with open(path, "wb") as f:
            f.write(content)
        return str(path)

    async def save_uploaded_file_async(
        self, doc: KbDocument, content: bytes, ext: str
    ) -> str:
        """``save_uploaded_file`` вне event loop (#47).

        Блокирующая запись 20 MB держит loop на всё время — все запросы встают
        за upload («uploads занимают API worker»). Синхронный вариант остаётся для
        фона (URL refetch, тесты); путь HTTP-запроса обязан вызывать этот метод.
        """
        return await asyncio.to_thread(self.save_uploaded_file, doc, content, ext)

    async def process_document(self, doc_id: str, kb_id: str):
        """Точка входа фоновой задачи: статус, parse, chunk, embed, upsert.

        Не на пути upload-запроса (#47): `upload_kb_files` сохраняет байты и строку,
        дальше — планировщик. Повтор для `processing` допустим (прерванный проход);
        не только `pending`, но `ready` здесь не переиндексируется.
        """
        async with database.AsyncSessionLocal() as session:
            stmt = select(KbDocument).where(
                KbDocument.id == doc_id, KbDocument.kb_id == kb_id
            )
            res = await session.execute(stmt)
            doc = res.scalar_one_or_none()
            if not doc:
                return
            if getattr(doc, "status", None) not in ("pending", "processing"):
                return

            object.__setattr__(doc, "status", "processing")
            object.__setattr__(doc, "processing_stage", "parsing")
            await session.commit()

            try:
                # Chunking и embedding — только из KB
                kb = await session.scalar(
                    select(KnowledgeBase).where(KnowledgeBase.id == kb_id)
                )
                if not kb:
                    raise ValueError("KB not found")

                # parse (с retry)
                storage_path = str(getattr(doc, "storage_path", ""))
                file_type = str(getattr(doc, "file_type", "") or "")
                text = self.parser.parse_with_retry(storage_path, file_type)
                if not text.strip():
                    raise RuntimeError(INVALID_TEXT_EMPTY_MESSAGE)

                object.__setattr__(doc, "processing_stage", "chunking")
                await session.commit()

                # chunk (getattr + cast для статического чекера SA)
                chunk_size = cast(int, getattr(kb, "chunk_size", 512))
                chunk_overlap = cast(int, getattr(kb, "chunk_overlap", 64))
                chunks = self.parser.chunk_text(text, chunk_size, chunk_overlap)
                if not chunks:
                    raise ValueError("No chunks generated")

                model = cast(str, getattr(kb, "embedding_model", "BAAI/bge-m3"))
                base_url = cast(str | None, getattr(kb, "embedding_base_url", None))
                api_key = get_embedding_api_key(kb)

                object.__setattr__(doc, "processing_stage", "embedding")
                await session.commit()

                embeddings = await self.parser.embed_texts(
                    chunks, model, base_url, api_key=api_key
                )
                if len(embeddings) != len(chunks):
                    raise ValueError("Embedding count mismatch")

                # Legacy-строки без колонки: self-heal по ИЗМЕРЕННОЙ ширине, не по имени модели
                measured_dimension = len(embeddings[0]) if embeddings else 0
                if measured_dimension and getattr(kb, "embedding_dimension", None) != measured_dimension:
                    object.__setattr__(kb, "embedding_dimension", measured_dimension)

                # подготовка точек Qdrant (batch)
                points = []
                chunk_records = []
                # metadata источника (URL для crawl-страниц)
                doc_metadata = getattr(doc, "metadata_json", None) or {}
                source_agent_id = getattr(doc, "source_agent_id", None)

                for idx, (chunk_text, emb) in enumerate(
                    zip(chunks, embeddings, strict=True)
                ):
                    point_id = str(uuid.uuid4())
                    payload = {
                        "kb_id": kb_id,
                        "doc_id": doc_id,
                        "chunk_index": idx,
                        "text": chunk_text[:2000],  # обрезка
                        "filename": getattr(doc, "filename", ""),
                        # metadata источника для отображения в retrieval
                        "source_type": doc_metadata.get("source_type", "file"),
                        "source_url": doc_metadata.get("source_url", ""),
                        "source_title": doc_metadata.get("source_title", ""),
                        "source_agent_id": source_agent_id,
                    }
                    points.append({"id": point_id, "vector": emb, "payload": payload})

                    ch = KbChunk(
                        kb_id=kb_id,
                        doc_id=doc_id,
                        vector_id=point_id,
                        chunk_index=idx,
                    )
                    chunk_records.append(ch)

                object.__setattr__(doc, "processing_stage", "indexing")
                await session.commit()

                # batch upsert (≤100)
                await self.qdrant.batch_upsert_points(kb_id, points, batch_size=100)

                # вставка chunks
                session.add_all(chunk_records)
                object.__setattr__(doc, "status", "ready")
                object.__setattr__(doc, "processing_stage", "done")
                object.__setattr__(doc, "chunk_count", len(chunks))
                object.__setattr__(doc, "error_message", None)
                # Блокировка embedding-конфига KB после первого успешного индекса
                if not bool(getattr(kb, "is_locked", False)):
                    object.__setattr__(kb, "is_locked", True)

                # #47 `document.indexed`: в той же транзакции; INSERT в очередь — HTTP POST у планировщика
                await enqueue_webhook_for_agent_id(
                    session,
                    getattr(doc, "source_agent_id", None),
                    "document.indexed",
                    {
                        "document_id": doc_id,
                        "filename": getattr(doc, "filename", ""),
                        "chunk_count": len(chunks),
                    },
                )
                await session.commit()
                logger.info(
                    "Документ %s проиндексирован: %s чанков",
                    doc_id,
                    len(chunks),
                    extra={"event": "knowledge.document.indexed", "kb_id": kb_id, "results_count": len(chunks)},
                )

            except Exception as e:
                # Ловим все исключения и ставим error; успех/провал — по doc.status
                logger.error(
                    "Обработка документа %s не удалась: %s",
                    doc_id,
                    safe_error_message(e),
                    exc_info=True,
                    extra={"event": "knowledge.document.failed"},
                )
                object.__setattr__(doc, "status", "error")
                object.__setattr__(doc, "processing_stage", "failed")
                object.__setattr__(
                    doc, "error_message", _format_processing_error_message(e)
                )
                await session.commit()

    async def get_document_progress(self, doc_id: str, db: AsyncSession) -> dict:
        stmt = select(KbDocument).where(KbDocument.id == doc_id)
        res = await db.execute(stmt)
        doc = res.scalar_one_or_none()
        if not doc:
            return {"status": "not_found"}
        return {
            "status": getattr(doc, "status", None),
            "chunk_count": getattr(doc, "chunk_count", 0),
            # #47: upstream-причина как есть; UI решает, как показать
            "error_message": getattr(doc, "error_message", None),
            "processing_stage": getattr(doc, "processing_stage", None),
        }

    async def delete_document(self, kb_id: str, doc_id: str, db: AsyncSession):
        """Полное удаление: точки Qdrant → chunks → doc → файл."""
        # 1. Qdrant
        await self.qdrant.delete_points_by_doc_id(kb_id, doc_id)

        # 2. chunks
        await db.execute(delete(KbChunk).where(KbChunk.doc_id == doc_id))

        # 3. doc
        stmt = select(KbDocument).where(
            KbDocument.id == doc_id, KbDocument.kb_id == kb_id
        )
        res = await db.execute(stmt)
        doc = res.scalar_one_or_none()
        storage_path = str(getattr(doc, "storage_path", "")) if doc else ""
        if doc and storage_path and os.path.exists(storage_path):
            with contextlib.suppress(Exception):
                os.remove(storage_path)
        if doc:
            await db.delete(doc)
        await db.commit()
