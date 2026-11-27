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


class MacroService:
    """CRUD макросов в границах workspace (commit — здесь)."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._repo = MacroRepository(db)

    @staticmethod
    def serialize(macro: ReplyMacro) -> MacroPayload:
        return MacroPayload(
            id=macro.id,
            workspace_id=macro.workspace_id,
            name=macro.name,
            body=macro.body,
            created_by=macro.created_by,
            created_at=macro.created_at,
            updated_at=macro.updated_at,
        )

    async def load(self, macro_id: str, workspace_id: int) -> ReplyMacro:
        macro = await self._repo.get_in_workspace(macro_id, workspace_id)
        if macro is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Macro not found"
            )
        return macro

    async def list_for_workspace(self, workspace_id: int) -> list[MacroPayload]:
        rows = await self._repo.list_by_workspace(workspace_id)
        return [self.serialize(row) for row in rows]

    async def create(
        self,
        *,
        workspace_id: int,
        admin_id: int,
        payload: MacroCreateRequest,
    ) -> MacroPayload:
        macro = ReplyMacro(
            workspace_id=workspace_id,
            name=payload.name,
            body=payload.body,
            created_by=admin_id,
        )
        self._repo.add(macro)
        await self._db.commit()
        await self._repo.refresh(macro)
        logger.info(
            "Макрос %s создан в workspace %s",
            macro.id,
            workspace_id,
            extra={"event": "macro.created"},
        )
        return self.serialize(macro)

    async def update(
        self,
        *,
        macro_id: str,
        workspace_id: int,
        payload: MacroUpdateRequest,
    ) -> MacroPayload:
        macro = await self.load(macro_id, workspace_id)
        if payload.name is not None:
            macro.name = payload.name
        if payload.body is not None:
            macro.body = payload.body
        macro.updated_at = datetime.now(timezone.utc)
        await self._db.commit()
        await self._repo.refresh(macro)
        return self.serialize(macro)

    async def delete(self, *, macro_id: str, workspace_id: int) -> None:
        macro = await self.load(macro_id, workspace_id)
        await self._repo.delete(macro)
        await self._db.commit()
        logger.info(
            "Макрос %s удалён из workspace %s",
            macro_id,
            workspace_id,
            extra={"event": "macro.deleted"},
        )
