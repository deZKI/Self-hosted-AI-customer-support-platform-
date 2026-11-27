"""Макросы ответов оператора (#74): сохранённые фразы workspace в консоли.

Макрос — snippet в composer вместо повторного набора. **Scope workspace, не agent** —
одни housekeeping-ответы на всех агентов workspace.

Два правила модуля:

* **Без утечки существования.** Чужой workspace → тот же 404, что и несуществующий id.
  Все чтения/записи через ``_load_macro`` с фильтром workspace в запросе.
* **Лимиты — в схеме API.** ``MacroCreateRequest`` / ``MacroUpdateRequest``
  (``max_length=200`` / ``2500``) дают 422 до этого файла. Повторная проверка развела бы
  контракты; здесь только ``db.flush()`` — слишком длинное значение → integrity, не silent truncate.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.router import require_chat_operator
from app.api.schemas import (
    MacroCreateRequest,
    MacroListResponse,
    MacroPayload,
    MacroUpdateRequest,
)
from app.core.database import get_db
from app.modules.users.models import AdminUser
from app.modules.chat.models import ReplyMacro

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["macros"])


def serialize_macro(macro: ReplyMacro) -> MacroPayload:
    return MacroPayload(
        id=macro.id,
        workspace_id=macro.workspace_id,
        name=macro.name,
        body=macro.body,
        created_by=macro.created_by,
        created_at=macro.created_at,
        updated_at=macro.updated_at,
    )


def _require_workspace(current_user: AdminUser) -> int:
    """Workspace вызывающего или 400 — макрос без workspace нельзя привязать."""
    workspace_id = getattr(current_user, "workspace_id", None)
    if not workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current admin has no workspace assigned",
        )
    return int(workspace_id)


async def _load_macro(
    db: AsyncSession, macro_id: str, current_user: AdminUser
) -> ReplyMacro:
    """Один макрос *этого workspace* или 404.

    Чужой и отсутствующий — одна ветка: ответ не раскрывает, что именно.
    """
    workspace_id = _require_workspace(current_user)
    macro = await db.scalar(
        select(ReplyMacro).where(
            ReplyMacro.id == macro_id,
            ReplyMacro.workspace_id == workspace_id,
        )
    )
    if macro is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Macro not found"
        )
    return macro


@router.get("/admin/macros", response_model=MacroListResponse)
async def list_macros(
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Все макросы workspace вызывающего, по алфавиту для picker.

    ``total`` — длина того же scoped-набора, заголовок консоли совпадает со строками.
    """
    workspace_id = _require_workspace(current_user)
    rows = (
        await db.execute(
            select(ReplyMacro)
            .where(ReplyMacro.workspace_id == workspace_id)
            .order_by(ReplyMacro.name, ReplyMacro.id)
        )
    ).scalars().all()

    return MacroListResponse(
        items=[serialize_macro(row) for row in rows],
        total=len(rows),
    )


@router.post(
    "/admin/macros", response_model=MacroPayload, status_code=status.HTTP_201_CREATED
)
async def create_macro(
    payload: MacroCreateRequest,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Сохранить макрос. ``created_by`` — аутентифицированный admin, не из body."""
    workspace_id = _require_workspace(current_user)
    macro = ReplyMacro(
        workspace_id=workspace_id,
        name=payload.name,
        body=payload.body,
        created_by=current_user.id,
    )
    db.add(macro)
    await db.commit()
    await db.refresh(macro)
    logger.info("Макрос %s создан в workspace %s", macro.id, workspace_id, extra={"event": "macro.created"})
    return serialize_macro(macro)


@router.patch("/admin/macros/{macro_id}", response_model=MacroPayload)
async def update_macro(
    macro_id: str,
    payload: MacroUpdateRequest,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Частичное обновление: пишутся только поля из запроса консоли."""
    macro = await _load_macro(db, macro_id, current_user)

    if payload.name is not None:
        macro.name = payload.name
    if payload.body is not None:
        macro.body = payload.body
    # `onupdate=func.now()` на UPDATE, но server default — ставим и здесь для ответа
    # и сортировки «недавно изменённые» в консоли.
    macro.updated_at = datetime.now(timezone.utc)

    await db.commit()
    await db.refresh(macro)
    return serialize_macro(macro)


@router.delete("/admin/macros/{macro_id}")
async def delete_macro(
    macro_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Удалить макрос. Та же форма ответа, что у прочих admin DELETE."""
    macro = await _load_macro(db, macro_id, current_user)
    await db.delete(macro)
    await db.commit()
    logger.info("Макрос %s удалён из workspace %s", macro_id, macro.workspace_id, extra={"event": "macro.deleted"})
    return {"success": True}