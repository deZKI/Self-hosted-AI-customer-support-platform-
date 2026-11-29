"""Эндпоинты баз знаний (CRUD, bind, reset, probe embedding)."""

import logging
from typing import Any, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.exports.services import (

    get_current_admin,

    require_admin_or_super_admin,

    require_super_admin,

)
from app.modules.knowledge.entities import (
    KbDetail,
)
from app.modules.knowledge.schemas import (
    KbBindRequest,
    KbBindResponse,
    KbCreateRequest,
    KbDeleteResponse,
    KbEmbeddingTestRequest,
    KbEmbeddingTestResponse,
    KbListResponse,
    KbResetRequest,
    KbResetResponse,
    KbUpdateRequest,
)
from app.common import clip_text
from app.core.encryption import decrypt_api_key, encrypt_api_key
from app.core.database import get_db
from app.modules.users.exports.services import AdminPrincipal as AdminUser
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.constants import (
    PROBE_TEXT,
    PROBE_ERROR_MAX_LENGTH,
    PROVIDER_DEFAULT_BASE_URLS,
)
from app.modules.knowledge.deps import (
    require_workspace,
    load_kb_for_mutation,
)
from app.integrations.embeddings.document_parser import DocumentParser
from app.modules.knowledge.services.kb import KbService
from app.core.logging import safe_error_message

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["knowledge-bases"])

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
    return clip_text(
        detail,
        PROBE_ERROR_MAX_LENGTH,
        fallback="Embedding provider rejected the request",
    )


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
    """Привязанный агент на KB одним запросом (без N+1)."""
    from app.modules.agents.exports.services import AgentService

    return await AgentService(db).map_bound_by_kb(kb_ids)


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



@router.get("/knowledge-bases", response_model=KbListResponse)
async def list_knowledge_bases(
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Список KB workspace со счётчиками и привязанными агентами."""
    workspace_id = require_workspace(current_user)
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
    workspace_id = require_workspace(current_user)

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
    require_workspace(current_user)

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
    workspace_id = require_workspace(current_user)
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
    workspace_id = require_workspace(current_user)

    updates = payload.model_dump(exclude_unset=True)
    if "embedding_api_key" in updates:
        updates["embedding_api_key"] = encrypt_api_key(updates["embedding_api_key"])
    if "embedding_base_url" in updates and (
        updates.get("embedding_provider") or "custom"
    ) == "custom":
        _resolve_base_url("custom", updates["embedding_base_url"])

    if updates:
        kb = await load_kb_for_mutation(db, kb_id, workspace_id)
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
    workspace_id = require_workspace(current_user)
    kb = await load_kb_for_mutation(db, kb_id, workspace_id)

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

    from app.modules.knowledge.services.documents import KbDocumentProcessor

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
    workspace_id = require_workspace(current_user)

    await load_kb_for_mutation(db, kb_id, workspace_id)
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
    workspace_id = require_workspace(current_user)

    # Локальный import — модуль грузится без всего v1 router.
    from app.modules.agents.exports.services import build_agent_config_with_stats
    from app.modules.agents.exports.services import require_workspace_super_for_agent

    await require_workspace_super_for_agent(db, agent_id, current_user)

    agent = await KbService(session=db).bind_agent(agent_id, workspace_id, payload.kb_id)
    # Перечитать в этой сессии: сервис мог закрыть handle; ответ — committed binding.
    from app.modules.agents.exports.services import AgentService

    agent = await AgentService(db).get_row_by_id(agent_id)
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
