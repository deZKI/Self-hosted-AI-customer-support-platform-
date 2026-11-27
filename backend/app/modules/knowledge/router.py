"""Эндпоинты базы знаний (область workspace, без Tenant в пути запроса).

Workspace берётся из аутентифицированного админа. Чтение — для `admin`/`super_admin`; каждая мутация — `require_super_admin`.

Create и reset сначала пробуют embedding-провайдера, чтобы
`embedding_dimension` всегда была ИЗМЕРЕННОЙ длиной вектора, а не догадкой по имени модели.
"""

import logging

from app.core.logging import safe_error_message
import os
import shutil
import uuid
from typing import Any, Literal, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.router import (
    get_current_admin,
    require_admin_or_super_admin,
    require_super_admin,
)
from app.api.schemas import (
    FileItem,
    FileListResponse,
    FileUploadResponse,
    IndexRebuildRequest,
    IndexRebuildResponse,
    KbBindRequest,
    KbBindResponse,
    KbCreateRequest,
    KbDeleteResponse,
    KbDetail,
    KbEmbeddingTestRequest,
    KbEmbeddingTestResponse,
    KbIndexStatusResponse,
    KbListResponse,
    KbResetRequest,
    KbResetResponse,
    KbUpdateRequest,
    SiteCrawlRequest,
    SiteCrawlResponse,
    SourcesFileSummary,
    SourcesSummaryResponse,
    SourcesURLSummary,
    URLCancelResponse,
    URLCreateRequest,
    URLItem,
    URLListResponse,
    URLRefetchRequest,
    URLRefetchResponse,
)
from app.core.constants import ALLOWED_EXTENSIONS, MAX_FILES_PER_UPLOAD, MAX_FILE_SIZE
from app.core.encryption import decrypt_api_key, encrypt_api_key
from app.core.config import settings
from app.core.database import get_db
from app.i18n.core import get_localized_document_processing_error
from app.modules.users.models import AdminUser
from app.modules.agents.models import Agent
from app.modules.knowledge.models import KbDocument, KnowledgeBase, KbChunk, URLSource
from app.integrations.embeddings.document_parser import DocumentParser
from app.modules.knowledge.service import KbService
from app.integrations.redis.task_lock import TaskType, task_lock

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["knowledge-bases"])

# Текст для одного round-trip embed при probe провайдера.
PROBE_TEXT = "basjoo-capability-probe"
PROBE_ERROR_MAX_LENGTH = 300

# Дефолтные base URL по провайдеру; для `custom` base URL обязателен.
# `local` — self-hosted TEI (OpenAI-совместимый /v1/embeddings).
PROVIDER_DEFAULT_BASE_URLS = {
    "jina": "https://api.jina.ai/v1",
    "siliconflow": "https://api.siliconflow.cn/v1",
    "local": settings.local_embedding_base_url,
}

def _require_embedding_api_key(provider: str, api_key: Optional[str]) -> None:
    """У каждого провайдера нужен непустой ключ, кроме `local`.

    `local` — self-hosted TEI в приватной compose-сети: без учётных данных;
    пустой ключ там валиден и должен оставаться валидным.
    """
    if provider != "local" and not (api_key or "").strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Embedding API key is required",
        )


def _require_workspace(current_user: AdminUser) -> int:
    """Каждая операция KB — в границах workspace; без workspace — жёсткий 400."""
    workspace_id = getattr(current_user, "workspace_id", None)
    if not workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current admin has no workspace assigned",
        )
    return workspace_id


def _resolve_base_url(provider: str, base_url: Optional[str]) -> Optional[str]:
    """Base URL эмбеддингов для провайдера; валидация `custom`.

    У `local` как у hosted: явный URL важнее, иначе дефолт внутри сети.
    """
    cleaned = (base_url or "").strip()
    if provider == "custom":
        if not cleaned.startswith(("http://", "https://")):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Custom embedding provider requires an embedding_base_url "
                    "starting with http:// or https://"
                ),
            )
        return cleaned
    if cleaned:
        return cleaned
    return PROVIDER_DEFAULT_BASE_URLS.get(provider)


def _bound_message(detail: Any) -> str:
    text = str(detail).strip() or "Embedding provider rejected the request"
    return text[:PROBE_ERROR_MAX_LENGTH]


async def _probe_provider(
    provider: str,
    model: str,
    base_url: Optional[str],
    api_key: Optional[str],
) -> int:
    """Один probe-текст → ИЗМЕРЕННАЯ длина вектора.

    При ошибке — 400 с ограниченным сообщением провайдера; ничего не persist —
    плохой ключ не создаст строку KB.
    """
    resolved_base = _resolve_base_url(provider, base_url)
    try:
        vectors = await DocumentParser().embed_texts(
            [PROBE_TEXT], model, resolved_base, api_key=api_key
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning(
            "Проверка embedding-провайдера не удалась provider=%s model=%s: %s",
            provider,
            model,
            safe_error_message(exc),
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_bound_message(exc),
        ) from exc

    if not vectors:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Embedding provider returned no vectors",
        )
    dimension = len(vectors[0])
    if dimension <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Embedding provider returned an empty vector",
        )
    return dimension


async def _bound_agents_by_kb(
    db: AsyncSession, kb_ids: list[str]
) -> dict[str, dict[str, str]]:
    """Привязанный агент на KB одним запросом (без N+1).

    Удалённые не учитываем — иначе UI спрячет KB за мёртвым агентом.
    Paused — владелец. Второй рубеж после очистки `Agent.kb_id` при delete.
    """
    if not kb_ids:
        return {}
    result = await db.execute(
        select(Agent.id, Agent.name, Agent.kb_id).where(
            Agent.kb_id.in_(kb_ids),
            Agent.deleted_at.is_(None),
        )
    )
    return {
        agent_kb_id: {"id": agent_id, "name": agent_name}
        for agent_id, agent_name, agent_kb_id in result.all()
        if agent_kb_id
    }


def _kb_detail(
    kb: KnowledgeBase,
    detail: dict | None,
    bound_agent: dict[str, str] | None,
) -> KbDetail:
    """Собрать wire-представление KB из строки и счётчиков."""
    counts = detail or {}
    return KbDetail(
        id=kb.id,
        name=kb.name,
        workspace_id=getattr(kb, "workspace_id", None),
        embedding_provider=getattr(kb, "embedding_provider", None) or "jina",
        embedding_model=kb.embedding_model,
        embedding_base_url=getattr(kb, "embedding_base_url", None),
        embedding_batch_size=getattr(kb, "embedding_batch_size", None) or 4,
        embedding_dimension=getattr(kb, "embedding_dimension", None),
        chunk_size=kb.chunk_size,
        chunk_overlap=kb.chunk_overlap,
        status=str(getattr(kb, "status", "active")),
        is_locked=bool(getattr(kb, "is_locked", False)),
        error_message=getattr(kb, "error_message", None),
        document_count=counts.get("document_count", 0) or 0,
        ready_document_count=counts.get("ready_document_count", 0) or 0,
        total_chunks=counts.get("total_chunks", 0) or 0,
        bound_agent=bound_agent,
    )


async def build_kb_detail(
    db: AsyncSession, kb_id: str, workspace_id: int
) -> KbDetail:
    """Одна KB со счётчиками и агентом (404 вне workspace)."""
    service = KbService(session=db)
    kb = await service.get_knowledge_base(kb_id, workspace_id)
    if not kb:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Knowledge base not found"
        )
    detail = await service.get_kb_detail(kb_id, workspace_id)
    agents = await _bound_agents_by_kb(db, [kb_id])
    return _kb_detail(kb, detail, agents.get(kb_id))


async def _load_kb_for_mutation(
    db: AsyncSession, kb_id: str, workspace_id: int
) -> KnowledgeBase:
    kb = await KbService(session=db).get_knowledge_base(kb_id, workspace_id)
    if not kb:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Knowledge base not found"
        )
    return kb


@router.get("/knowledge-bases", response_model=KbListResponse)
async def list_knowledge_bases(
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Список KB workspace со счётчиками и привязанными агентами."""
    workspace_id = _require_workspace(current_user)
    service = KbService(session=db)
    kbs = await service.list_knowledge_bases(workspace_id)
    kb_ids = [kb.id for kb in kbs]
    bound_agents = await _bound_agents_by_kb(db, kb_ids)

    items: list[KbDetail] = []
    for kb in kbs:
        detail = await service.get_kb_detail(kb.id, workspace_id)
        items.append(_kb_detail(kb, detail, bound_agents.get(kb.id)))

    return KbListResponse(knowledge_bases=items, total=len(items))


@router.post(
    "/knowledge-bases",
    response_model=KbDetail,
    status_code=status.HTTP_201_CREATED,
)
async def create_knowledge_base(
    payload: KbCreateRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Создать KB: сначала probe провайдера; сохраняется измеренная ширина вектора."""
    require_super_admin(current_user)
    workspace_id = _require_workspace(current_user)

    _require_embedding_api_key(payload.embedding_provider, payload.embedding_api_key)
    dimension = await _probe_provider(
        payload.embedding_provider,
        payload.embedding_model,
        payload.embedding_base_url,
        payload.embedding_api_key,
    )

    kb = await KbService(session=db).create_knowledge_base(
        workspace_id,
        payload.name,
        embedding_provider=payload.embedding_provider,
        embedding_model=payload.embedding_model,
        embedding_base_url=_resolve_base_url(
            payload.embedding_provider, payload.embedding_base_url
        ),
        embedding_api_key=encrypt_api_key(payload.embedding_api_key),
        embedding_dimension=dimension,
        embedding_batch_size=payload.embedding_batch_size,
        chunk_size=payload.chunk_size,
        chunk_overlap=payload.chunk_overlap,
    )
    return await build_kb_detail(db, kb.id, workspace_id)


@router.post("/knowledge-bases/test-embedding", response_model=KbEmbeddingTestResponse)
async def test_embedding(
    payload: KbEmbeddingTestRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Проверить конфиг эмбеддинга без сохранения."""
    require_super_admin(current_user)
    _require_workspace(current_user)

    _require_embedding_api_key(payload.embedding_provider, payload.embedding_api_key)
    dimension = await _probe_provider(
        payload.embedding_provider,
        payload.embedding_model,
        payload.embedding_base_url,
        payload.embedding_api_key,
    )
    return KbEmbeddingTestResponse(
        success=True,
        dimension=dimension,
        message=f"Embedding provider reachable ({dimension} dimensions)",
    )


@router.get("/knowledge-bases/{kb_id}", response_model=KbDetail)
async def get_knowledge_base(
    kb_id: str,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Одна KB; из другого workspace — как несуществующая."""
    workspace_id = _require_workspace(current_user)
    return await build_kb_detail(db, kb_id, workspace_id)


@router.patch("/knowledge-bases/{kb_id}", response_model=KbDetail)
async def update_knowledge_base(
    kb_id: str,
    payload: KbUpdateRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Обновить конфиг KB; смена embedding запрещена, если уже есть содержимое."""
    require_super_admin(current_user)
    workspace_id = _require_workspace(current_user)

    updates = payload.model_dump(exclude_unset=True)
    if "embedding_api_key" in updates:
        updates["embedding_api_key"] = encrypt_api_key(updates["embedding_api_key"])
    if "embedding_base_url" in updates and (
        updates.get("embedding_provider") or "custom"
    ) == "custom":
        _resolve_base_url("custom", updates["embedding_base_url"])

    if updates:
        kb = await _load_kb_for_mutation(db, kb_id, workspace_id)
        # Размеры chunk — после слияния с БД: partial update мог затронуть одно поле.
        effective_chunk_size = int(updates.get("chunk_size", kb.chunk_size))
        effective_overlap = int(updates.get("chunk_overlap", kb.chunk_overlap))
        if effective_overlap >= effective_chunk_size:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="chunk_overlap must be smaller than chunk_size",
            )
        await KbService(session=db).update_kb_config(kb_id, workspace_id, updates)
    return await build_kb_detail(db, kb_id, workspace_id)


@router.post("/knowledge-bases/{kb_id}/reset", response_model=KbResetResponse)
async def reset_knowledge_base(
    kb_id: str,
    payload: KbResetRequest,
    background_tasks: BackgroundTasks,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Сброс KB: probe нового провайдера, пересоздать collection, переиндексировать документы."""
    require_super_admin(current_user)
    workspace_id = _require_workspace(current_user)
    kb = await _load_kb_for_mutation(db, kb_id, workspace_id)

    api_key = payload.embedding_api_key or decrypt_api_key(
        getattr(kb, "embedding_api_key", None)
    )
    _require_embedding_api_key(payload.embedding_provider, api_key)
    dimension = await _probe_provider(
        payload.embedding_provider,
        payload.embedding_model,
        payload.embedding_base_url,
        api_key,
    )

    result = await KbService(session=db).reset_knowledge_base(
        kb_id,
        workspace_id,
        embedding_provider=payload.embedding_provider,
        embedding_model=payload.embedding_model,
        embedding_base_url=_resolve_base_url(
            payload.embedding_provider, payload.embedding_base_url
        ),
        embedding_api_key=encrypt_api_key(api_key),
        embedding_dimension=dimension,
        embedding_batch_size=payload.embedding_batch_size,
    )

    from app.modules.knowledge.document_processor import KbDocumentProcessor

    processor = KbDocumentProcessor()
    doc_ids = [str(doc_id) for doc_id in result.get("doc_ids", [])]
    for doc_id in doc_ids:
        background_tasks.add_task(processor.process_document, doc_id, kb_id)

    await db.commit()

    return KbResetResponse(
        status=str(result.get("status", "active")),
        kb_id=kb_id,
        requeued_documents=len(doc_ids),
        doc_ids=doc_ids,
    )


@router.delete("/knowledge-bases/{kb_id}", response_model=KbDeleteResponse)
async def delete_knowledge_base(
    kb_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Удалить KB; 409, пока привязан агент.

    Чужой workspace — как несуществующая KB: scoped pre-load даёт 404 раньше
    no-op в сервисе, строка существования не светится.
    """
    require_super_admin(current_user)
    workspace_id = _require_workspace(current_user)

    await _load_kb_for_mutation(db, kb_id, workspace_id)
    await KbService(session=db).delete_knowledge_base(kb_id, workspace_id)
    return KbDeleteResponse(deleted=True)


@router.put("/agents/{agent_id}/knowledge-base", response_model=KbBindResponse)
async def bind_agent_knowledge_base(
    agent_id: str,
    payload: KbBindRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Привязать, перепривязать или отвязать (`kb_id: null`) KB агента."""
    require_super_admin(current_user)
    workspace_id = _require_workspace(current_user)

    # Локальный import — модуль грузится без всего v1 router.
    from app.modules.agents.deps import build_agent_config_with_stats, require_workspace_super_for_agent

    await require_workspace_super_for_agent(db, agent_id, current_user)

    agent = await KbService(session=db).bind_agent(agent_id, workspace_id, payload.kb_id)
    # Перечитать в этой сессии: сервис мог закрыть handle; ответ — committed binding.
    agent = (
        await db.execute(select(Agent).where(Agent.id == agent_id))
    ).scalar_one_or_none()
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Agent {agent_id} not found"
        )

    kb_detail = None
    if agent.kb_id:
        kb_detail = await build_kb_detail(db, agent.kb_id, workspace_id)

    return KbBindResponse(
        agent=await build_agent_config_with_stats(agent, db),
        knowledge_base=kb_detail,
    )


async def kb_document_counts(db: AsyncSession, kb_id: str) -> dict[str, int]:
    """Хелпер счётчиков для тестов и сборки детали KB."""
    document_count = await db.scalar(
        select(func.count(KbDocument.id)).where(KbDocument.kb_id == kb_id)
    )
    ready_count = await db.scalar(
        select(func.count(KbDocument.id)).where(
            KbDocument.kb_id == kb_id, KbDocument.status == "ready"
        )
    )
    return {
        "document_count": document_count or 0,
        "ready_document_count": ready_count or 0,
    }


# ============================================================================
# Маршруты источников KB (URL / files / index)
# ============================================================================
#
# URL, документ и индекс принадлежат *knowledge base*, не агенту. Handlers с `kb_id`,
# без `require_bound_kb`: непривязанная KB — полноценная, ingest без агента.
#
# Единственные маршруты source/file/index.

EXT_TO_MIME = {
    "txt": "text/plain",
    "md": "text/markdown",
    "html": "text/html",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

URL_DOC_PREFIX = "url\\_%"

async def _load_kb_in_workspace(
    db: AsyncSession, kb_id: str, current_user: AdminUser
) -> KnowledgeBase:
    """Загрузить KB по id в workspace вызывающего; иначе 404."""
    workspace_id = _require_workspace(current_user)
    return await _load_kb_for_mutation(db, kb_id, workspace_id)

async def _url_documents_by_url_id(
    db: AsyncSession, kb_id: str, url_ids: list[int]
) -> dict[int, KbDocument]:
    """Сопоставление id URL → KbDocument после ingest.

    Имена ``url_{url_id}.txt``. В фикстурах бывает нечисловое имя — матч первому URL
    без документа (как на старом agent-scoped маршруте).
    """
    if not url_ids:
        return {}

    docs_by_url_id: dict[int, KbDocument] = {}
    doc_filenames = [f"url_{url_id}.txt" for url_id in url_ids]
    result = await db.execute(
        select(KbDocument).where(
            KbDocument.kb_id == kb_id,
            KbDocument.filename.in_(doc_filenames),
        )
    )
    for doc in result.scalars().all():
        if doc.filename.startswith("url_") and doc.filename.endswith(".txt"):
            try:
                docs_by_url_id[int(doc.filename[4:-4])] = doc
            except ValueError:
                continue

    loose_result = await db.execute(
        select(KbDocument).where(
            KbDocument.kb_id == kb_id,
            KbDocument.filename.like("url%"),
        )
    )
    for doc in loose_result.scalars().all():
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
    stmt = (
        select(URLSource)
        .where(URLSource.kb_id == kb_id)
        .order_by(URLSource.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    url_sources = list((await db.execute(stmt)).scalars().all())

    total = (
        await db.scalar(
            select(func.count(URLSource.id)).where(URLSource.kb_id == kb_id)
        )
    ) or 0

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
    from app.modules.knowledge.models import normalize_url
    from app.modules.knowledge.url_service import process_url_refetch

    new_url_ids: list[int] = []
    for url_str in payload.urls:
        normalized = normalize_url(url_str)
        exists = (
            await db.execute(
                select(URLSource).where(
                    URLSource.kb_id == kb_id,
                    URLSource.normalized_url == normalized,
                )
            )
        ).scalar_one_or_none()
        if exists:
            continue
        url_source = URLSource(
            kb_id=kb_id, url=url_str, normalized_url=normalized, status="pending"
        )
        db.add(url_source)
        await db.flush()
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
            # Строка остаётся `pending`; подхватит catch-all планировщика.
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
    """Удалить документы ``url_{id}.txt``, производные от URL KB.

    Общий каскад для `delete_kb_url` и `clear_kb_urls`: Qdrant, `KbChunk`, файлы,
    строка `KbDocument`. URLSource не трогаем; commit — у вызывающего.

    `source_agent_id` — только ingest этого агента на общей KB;
    `url_ids` — только эти URL (`None` — все URL-документы KB).
    """
    from app.integrations.qdrant.service import QdrantKbService

    filters = [
        KbDocument.kb_id == kb_id,
        KbDocument.filename.like(URL_DOC_PREFIX, escape="\\"),
    ]
    if source_agent_id is not None:
        filters.append(KbDocument.source_agent_id == source_agent_id)
    if url_ids is not None:
        filters.append(
            KbDocument.filename.in_([f"url_{url_id}.txt" for url_id in url_ids])
        )

    url_docs = list(
        (await db.execute(select(KbDocument).where(*filters))).scalars().all()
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
            # Очистка Qdrant — best-effort: сбой не отменяет удаление в БД.
            logger.warning(
                "Не удалось удалить точки Qdrant для документа %s: %s",
                doc.id,
                safe_error_message(exc),
            )

    doc_ids = [doc.id for doc in url_docs]
    chunk_result = await db.execute(delete(KbChunk).where(KbChunk.doc_id.in_(doc_ids)))
    counters["chunks"] = chunk_result.rowcount or 0

    for doc in url_docs:
        storage_path = getattr(doc, "storage_path", None)
        if storage_path and os.path.exists(storage_path):
            try:
                doc_dir = os.path.dirname(storage_path)
                if doc_dir and os.path.exists(doc_dir):
                    shutil.rmtree(doc_dir)
                    counters["files"] += 1
            except Exception as exc:
                logger.warning("Не удалось удалить файл документа %s: %s", doc.id, safe_error_message(exc))

    await db.execute(delete(KbDocument).where(KbDocument.id.in_(doc_ids)))
    counters["docs"] = len(url_docs)
    return counters

async def delete_kb_url(db: AsyncSession, kb_id: str, url_id: int) -> dict[str, Any]:
    """Удалить строку URL *и* производные document/chunks/точки."""
    url_source = await db.get(URLSource, url_id)
    if url_source is None or url_source.kb_id != kb_id:
        raise HTTPException(status_code=404, detail="URL not found")
    await _delete_url_documents(db, kb_id, url_ids=[url_id])
    await db.delete(url_source)
    await db.commit()
    return {"success": True}

async def clear_kb_urls(
    db: AsyncSession,
    kb_id: str,
    source_agent_id: Optional[str] = None,
) -> dict[str, Any]:
    """Очистить URL-источники KB и производные данные.

    `source_agent_id` сужает удаление *документов* до ingest агента на общей KB.
    Строки URL — собственность KB, удаляются все.
    """
    deleted_url_count = (
        await db.scalar(
            select(func.count(URLSource.id)).where(URLSource.kb_id == kb_id)
        )
    ) or 0

    counters = await _delete_url_documents(
        db, kb_id, source_agent_id=source_agent_id, url_ids=None
    )

    await db.execute(delete(URLSource).where(URLSource.kb_id == kb_id))
    await db.commit()

    return {
        "success": True,
        "message": "All URLs and their knowledge base data cleared successfully",
        # "items cleared on this surface" = URL rows, matching `files:clear_all`.
        # `counters["docs"]` is 0 for a URL that never got indexed, which made
        # UI мог показать «очищено 0», хотя список уже пуст.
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
    filters = [
        KbDocument.kb_id == kb_id,
        ~KbDocument.filename.like(URL_DOC_PREFIX, escape="\\"),
    ]
    if source == "own" and source_agent_id is not None:
        filters.append(
            or_(
                KbDocument.source_agent_id == source_agent_id,
                KbDocument.source_agent_id.is_(None),
            )
        )

    docs = list(
        (
            await db.execute(
                select(KbDocument)
                .where(*filters)
                .order_by(KbDocument.created_at.desc())
                .offset(skip)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    total = (await db.scalar(select(func.count(KbDocument.id)).where(*filters))) or 0

    items: list[FileItem] = []
    for doc in docs:
        doc_status = doc.status
        error_message = None
        error_detail = None
        if doc_status == "error":
            doc_status = "failed"
            # #47: `error_message` в БД — сырой upstream (401 от embeddings API);
            # в UI as-is; локализованная фраза — fallback при пустой колонке.
            # Ключ `error_message` в API — по-прежнему «дружелюбный» текст для клиентов.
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
    """Фаза 1 two-phase upload (#47): байты + строка в очереди.

    Без parse/chunk/embed в запросе: файл на диск, строка `kb_documents` в стадии
    `uploaded`; дальше `process_pending_documents` (`parsing` → … → `done`).
    Upload 20 MB = multipart + INSERT; `GET /health` не стоит за embedding.
    """
    from app.modules.knowledge.document_processor import (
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
        # Санитизация до INSERT: имя в БД, list API, download и файл на диске совпадают.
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
            # Запись вне event loop: блокирующие 20 MB глушили бы API (#47).
            storage_path = await processor.save_uploaded_file_async(doc, content, ext)
            object.__setattr__(doc, "storage_path", storage_path)
            object.__setattr__(doc, "file_type", ext)
            # Two-phase (#47): байты на диске, строка принята — `processing`/`uploaded`
            # с момента ответа. Parse/chunk/embed — у document_processing_scheduler.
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
            logger.exception("Загрузка файла %s не удалась: %s", filename, safe_error_message(exc))
            failed += 1
            errors.append(f"{filename}: {str(exc)}")

    await db.commit()

    return FileUploadResponse(
        uploaded=uploaded, failed=failed, files=items, errors=errors
    )

async def delete_kb_file(db: AsyncSession, kb_id: str, file_id: str) -> dict[str, Any]:
    from app.modules.knowledge.document_processor import KbDocumentProcessor

    doc = (
        await db.execute(
            select(KbDocument).where(
                KbDocument.id == file_id, KbDocument.kb_id == kb_id
            )
        )
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(status_code=404, detail="File not found")

    await KbDocumentProcessor().delete_document(kb_id, file_id, db)
    return {"success": True}

async def clear_kb_files(db: AsyncSession, kb_id: str) -> dict[str, Any]:
    """Удалить все загруженные (не URL) документы KB."""
    from app.modules.knowledge.document_processor import KbDocumentProcessor

    doc_ids = [
        row[0]
        for row in (
            await db.execute(
                select(KbDocument.id).where(
                    KbDocument.kb_id == kb_id,
                    ~KbDocument.filename.like(URL_DOC_PREFIX, escape="\\"),
                )
            )
        ).all()
    ]

    processor = KbDocumentProcessor()
    for doc_id in doc_ids:
        try:
            await processor.delete_document(kb_id, doc_id, db)
        except Exception as exc:
            logger.warning("Не удалось удалить документ %s: %s", doc_id, safe_error_message(exc))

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
    from app.modules.knowledge.url_service import process_url_refetch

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
    """Отменить активные crawl/refetch задачи KB."""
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
    """Crawl всего сайта для KB (детали — в сервисе)."""
    import asyncio

    from app.modules.knowledge.url_service import process_site_crawl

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
    from app.modules.knowledge.url_service import process_index_rebuild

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
        # Форму task dict задаёт acquire_task; неожиданный вид → нет job_id, не 500 на poll.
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
    """Счётчики URL и файлов для одной KB (единственный ключ области)."""
    # Каждая строка URL в `total` при любом статусе: один failed URL — total=1, не ноль.
    url_total = (
        await db.scalar(
            select(func.count(URLSource.id)).where(URLSource.kb_id == kb_id)
        )
    ) or 0
    url_indexed = (
        await db.scalar(
            select(func.count(URLSource.id)).where(
                URLSource.kb_id == kb_id, URLSource.is_indexed == True  # noqa: E712
            )
        )
    ) or 0
    url_size_bytes = (
        await db.scalar(
            select(func.sum(func.length(URLSource.content))).where(
                URLSource.kb_id == kb_id, URLSource.status == "success"
            )
        )
    ) or 0

    # Только загруженные файлы: list скрывает `url_*.txt` — тот же фильтр, иначе карточка ≠ список.
    own_files = (
        KbDocument.kb_id == kb_id,
        ~KbDocument.filename.like(URL_DOC_PREFIX, escape="\\"),
    )
    file_total = (
        await db.scalar(select(func.count(KbDocument.id)).where(*own_files))
    ) or 0
    file_ready = (
        await db.scalar(
            select(func.count(KbDocument.id)).where(
                *own_files, KbDocument.status == "ready"
            )
        )
    ) or 0
    file_processing = (
        await db.scalar(
            select(func.count(KbDocument.id)).where(
                *own_files,
                KbDocument.status.in_(["pending", "processing"]),
            )
        )
    ) or 0
    file_size_bytes = (
        await db.scalar(select(func.sum(KbDocument.file_size)).where(*own_files))
    ) or 0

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

# ── canonical routes ─────────────────────────────────────────────────────────

@router.get("/knowledge-bases/{kb_id}/urls:list", response_model=URLListResponse)
async def list_kb_urls(
    kb_id: str,
    skip: int = 0,
    limit: int = 100,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """URL-источники KB; работает без привязанного агента."""
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await build_kb_url_list(db, kb_id, skip, limit)

@router.post("/knowledge-bases/{kb_id}/urls:create", response_model=URLListResponse)
async def create_kb_urls_endpoint(
    kb_id: str,
    payload: URLCreateRequest,
    background_tasks: BackgroundTasks,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Добавить URL в непривязанную KB и поставить первый fetch."""
    require_super_admin(current_user)
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await create_kb_urls(db, kb_id, payload, background_tasks)

@router.delete("/knowledge-bases/{kb_id}/urls:delete")
async def delete_kb_url_endpoint(
    kb_id: str,
    url_id: int,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await delete_kb_url(db, kb_id, url_id)

@router.post("/knowledge-bases/{kb_id}/urls:clear_all")
async def clear_kb_urls_endpoint(
    kb_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await clear_kb_urls(db, kb_id)

@router.post("/knowledge-bases/{kb_id}/urls:repair-indexed-status")
async def repair_kb_url_indexed_status(
    kb_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Выставить is_indexed по KbDocument, если fetch успешен, а флаг остался false."""
    from app.modules.knowledge.url_service import repair_url_indexed_status

    require_super_admin(current_user)
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await repair_url_indexed_status(kb_id)

@router.post("/knowledge-bases/{kb_id}/urls:refetch", response_model=URLRefetchResponse)
async def refetch_kb_urls_endpoint(
    kb_id: str,
    payload: URLRefetchRequest,
    background_tasks: BackgroundTasks,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await refetch_kb_urls(db, kb_id, payload, background_tasks)

@router.post("/knowledge-bases/{kb_id}/urls:cancel", response_model=URLCancelResponse)
async def cancel_kb_url_tasks_endpoint(
    kb_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await cancel_kb_url_tasks(kb_id)

@router.post("/knowledge-bases/{kb_id}/urls:crawl_site", response_model=SiteCrawlResponse)
async def crawl_kb_site_endpoint(
    kb_id: str,
    payload: SiteCrawlRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await crawl_kb_site(kb_id, payload)

@router.post("/knowledge-bases/{kb_id}/urls:discover")
async def discover_kb_urls_endpoint(
    kb_id: str,
    url: str,
    max_depth: int = 1,
    max_pages: int = 10,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await discover_urls_for_site(url, max_depth=max_depth, max_pages=max_pages)

@router.get("/knowledge-bases/{kb_id}/files:list", response_model=FileListResponse)
async def list_kb_files_endpoint(
    kb_id: str,
    http_request: Request,
    skip: int = 0,
    limit: int = 100,
    source: Literal["all", "own"] = "all",
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await list_kb_files(
        db, kb_id, http_request, skip, limit, source=source
    )

@router.post("/knowledge-bases/{kb_id}/files:upload", response_model=FileUploadResponse)
async def upload_kb_files_endpoint(
    kb_id: str,
    files: list[UploadFile] = File(...),
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Загрузка файлов в непривязанную KB и очередь обработки.

    #47: тяжёлую работу забирает планировщик, здесь не await.
    """
    require_super_admin(current_user)
    kb = await _load_kb_in_workspace(db, kb_id, current_user)
    return await upload_kb_files(db, kb, files)

@router.delete("/knowledge-bases/{kb_id}/files:delete")
async def delete_kb_file_endpoint(
    kb_id: str,
    file_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await delete_kb_file(db, kb_id, file_id)

@router.post("/knowledge-bases/{kb_id}/files:clear_all")
async def clear_kb_files_endpoint(
    kb_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await clear_kb_files(db, kb_id)

@router.post("/knowledge-bases/{kb_id}/index:rebuild", response_model=IndexRebuildResponse)
async def rebuild_kb_index_endpoint(
    kb_id: str,
    payload: IndexRebuildRequest,
    background_tasks: BackgroundTasks,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await rebuild_kb_index(kb_id, payload, background_tasks)

@router.get("/knowledge-bases/{kb_id}/index:status", response_model=KbIndexStatusResponse)
async def kb_index_status_endpoint(
    kb_id: str,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    await _load_kb_in_workspace(db, kb_id, current_user)
    state, job_id = kb_task_status(kb_id)
    return KbIndexStatusResponse(
        kb_id=kb_id, job_id=job_id, status=state, result=None
    )

@router.get(
    "/knowledge-bases/{kb_id}/sources:summary", response_model=SourcesSummaryResponse
)
async def kb_sources_summary_endpoint(
    kb_id: str,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    await _load_kb_in_workspace(db, kb_id, current_user)
    return await build_kb_sources_summary(db, kb_id)
