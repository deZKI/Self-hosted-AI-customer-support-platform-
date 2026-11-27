"""Макросы ответов оператора (#74)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.entities import MacroPayload
from app.modules.chat.models import ReplyMacro
from app.modules.chat.repositories.macro_repository import MacroRepository
from app.modules.chat.schemas import MacroCreateRequest, MacroUpdateRequest

logger = logging.getLogger(__name__)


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


async def load_macro(
    db: AsyncSession, macro_id: str, workspace_id: int
) -> ReplyMacro:
    """Macro в workspace; чужой/отсутствующий — одинаковый 404."""
    macro = await MacroRepository(db).get_in_workspace(macro_id, workspace_id)
    if macro is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Macro not found"
        )
    return macro


async def list_macros_for_workspace(
    db: AsyncSession, workspace_id: int
) -> list[MacroPayload]:
    rows = await MacroRepository(db).list_by_workspace(workspace_id)
    return [serialize_macro(row) for row in rows]


async def create_macro(
    db: AsyncSession,
    *,
    workspace_id: int,
    admin_id: int,
    payload: MacroCreateRequest,
) -> MacroPayload:
    repo = MacroRepository(db)
    macro = ReplyMacro(
        workspace_id=workspace_id,
        name=payload.name,
        body=payload.body,
        created_by=admin_id,
    )
    repo.add(macro)
    await db.commit()
    await repo.refresh(macro)
    logger.info(
        "Макрос %s создан в workspace %s",
        macro.id,
        workspace_id,
        extra={"event": "macro.created"},
    )
    return serialize_macro(macro)


async def update_macro(
    db: AsyncSession,
    *,
    macro_id: str,
    workspace_id: int,
    payload: MacroUpdateRequest,
) -> MacroPayload:
    repo = MacroRepository(db)
    macro = await load_macro(db, macro_id, workspace_id)
    if payload.name is not None:
        macro.name = payload.name
    if payload.body is not None:
        macro.body = payload.body
    macro.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await repo.refresh(macro)
    return serialize_macro(macro)


async def delete_macro(
    db: AsyncSession, *, macro_id: str, workspace_id: int
) -> None:
    repo = MacroRepository(db)
    macro = await load_macro(db, macro_id, workspace_id)
    await repo.delete(macro)
    await db.commit()
    logger.info(
        "Макрос %s удалён из workspace %s",
        macro_id,
        workspace_id,
        extra={"event": "macro.deleted"},
    )
