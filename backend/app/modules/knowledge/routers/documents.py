"""Эндпоинты загруженных файлов KB."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, File, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.exports.services import (

    get_current_admin,

    require_admin_or_super_admin,

    require_super_admin,

)
from app.modules.knowledge.schemas import FileListResponse, FileUploadResponse
from app.core.database import get_db
from app.modules.users.exports.services import AdminPrincipal as AdminUser
from app.modules.knowledge.deps import load_kb_in_workspace
from app.modules.knowledge.services import sources as sources_service

router = APIRouter(prefix="/api/v1", tags=["knowledge-documents"])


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
    await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.list_kb_files(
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
    kb = await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.upload_kb_files(db, kb, files)


@router.delete("/knowledge-bases/{kb_id}/files:delete")
async def delete_kb_file_endpoint(
    kb_id: str,
    file_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.delete_kb_file(db, kb_id, file_id)


@router.post("/knowledge-bases/{kb_id}/files:clear_all")
async def clear_kb_files_endpoint(
    kb_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    require_super_admin(current_user)
    await load_kb_in_workspace(db, kb_id, current_user)
    return await sources_service.clear_kb_files(db, kb_id)
