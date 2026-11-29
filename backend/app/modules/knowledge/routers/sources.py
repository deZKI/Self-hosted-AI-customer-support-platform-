"""Эндпоинты URL-источников и сводки sources."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.exports.services import (

    get_current_admin,

    require_admin_or_super_admin,

    require_super_admin,

)
from app.modules.knowledge.schemas import (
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
from app.core.database import get_db
from app.modules.users.exports.services import AdminPrincipal as AdminUser
from app.modules.knowledge.deps import load_kb_in_workspace
from app.modules.knowledge.services import sources as sources_service
from app.modules.knowledge.services.url import repair_url_indexed_status

router = APIRouter(prefix="/api/v1", tags=["knowledge-sources"])


@router.get("/knowledge-bases/{kb_id}/urls:list", response_model=URLListResponse)
async def list_kb_urls(
    kb_id: str,
    skip: int = 0,
    limit: int = 100,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """URL-источники KB; работает без привязанного агента."""
    await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.build_kb_url_list(db, kb_id, skip, limit)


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
    await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.create_kb_urls(db, kb_id, payload, background_tasks)


@router.delete("/knowledge-bases/{kb_id}/urls:delete")
async def delete_kb_url_endpoint(
    kb_id: str,
    url_id: int,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.delete_kb_url(db, kb_id, url_id)


@router.post("/knowledge-bases/{kb_id}/urls:clear_all")
async def clear_kb_urls_endpoint(
    kb_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.clear_kb_urls(db, kb_id)


@router.post("/knowledge-bases/{kb_id}/urls:repair-indexed-status")
async def repair_kb_url_indexed_status(
    kb_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Выставить is_indexed по KbDocument, если fetch успешен, а флаг остался false."""
    require_super_admin(current_user)
    await load_kb_in_workspace(db, kb_id, current_user)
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
    await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.refetch_kb_urls(db, kb_id, payload, background_tasks)


@router.post("/knowledge-bases/{kb_id}/urls:cancel", response_model=URLCancelResponse)
async def cancel_kb_url_tasks_endpoint(
    kb_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.cancel_kb_url_tasks(kb_id)


@router.post("/knowledge-bases/{kb_id}/urls:crawl_site", response_model=SiteCrawlResponse)
async def crawl_kb_site_endpoint(
    kb_id: str,
    payload: SiteCrawlRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.crawl_kb_site(kb_id, payload)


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
    await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.discover_urls_for_site(
        url, max_depth=max_depth, max_pages=max_pages
    )


@router.post("/knowledge-bases/{kb_id}/index:rebuild", response_model=IndexRebuildResponse)
async def rebuild_kb_index_endpoint(
    kb_id: str,
    payload: IndexRebuildRequest,
    background_tasks: BackgroundTasks,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.rebuild_kb_index(kb_id, payload, background_tasks)


@router.get("/knowledge-bases/{kb_id}/index:status", response_model=KbIndexStatusResponse)
async def kb_index_status_endpoint(
    kb_id: str,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    await load_kb_in_workspace(db, kb_id, current_user)
    state, job_id = sources_service.kb_task_status(kb_id)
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
    await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.build_kb_sources_summary(db, kb_id)
