"""HTTP: макросы ответов оператора (#74)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.auth.exports import require_chat_operator
from app.modules.chat.deps import require_workspace
from app.modules.chat.entities import MacroPayload
from app.modules.chat.schemas import (
    MacroCreateRequest,
    MacroListResponse,
    MacroUpdateRequest,
)
from app.modules.chat.services import macros as macros_service
from app.modules.users.exports import AdminUser

router = APIRouter(prefix="/api/v1", tags=["macros"])


@router.get("/admin/macros", response_model=MacroListResponse)
async def list_macros(
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Все макросы workspace вызывающего, по алфавиту для picker."""
    workspace_id = require_workspace(current_user)
    items = await macros_service.list_macros_for_workspace(db, workspace_id)
    return MacroListResponse(items=items, total=len(items))


@router.post(
    "/admin/macros", response_model=MacroPayload, status_code=status.HTTP_201_CREATED
)
async def create_macro(
    payload: MacroCreateRequest,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Сохранить макрос. ``created_by`` — аутентифицированный admin, не из body."""
    workspace_id = require_workspace(current_user)
    return await macros_service.create_macro(
        db,
        workspace_id=workspace_id,
        admin_id=current_user.id,
        payload=payload,
    )


@router.patch("/admin/macros/{macro_id}", response_model=MacroPayload)
async def update_macro(
    macro_id: str,
    payload: MacroUpdateRequest,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Частичное обновление: пишутся только поля из запроса консоли."""
    workspace_id = require_workspace(current_user)
    return await macros_service.update_macro(
        db, macro_id=macro_id, workspace_id=workspace_id, payload=payload
    )


@router.delete("/admin/macros/{macro_id}")
async def delete_macro(
    macro_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Удалить макрос. Та же форма ответа, что у прочих admin DELETE."""
    workspace_id = require_workspace(current_user)
    await macros_service.delete_macro(
        db, macro_id=macro_id, workspace_id=workspace_id
    )
    return {"success": True}
