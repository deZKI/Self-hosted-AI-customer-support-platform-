"""Dependency Injection и общие проверки HTTP-слоя Chat."""

from __future__ import annotations

from fastapi import HTTPException, status

from app.modules.users.exports.services import AdminPrincipal as AdminUser


def require_workspace(current_user: AdminUser) -> int:
    """Workspace вызывающего или 400 — операции без workspace запрещены."""
    workspace_id = getattr(current_user, "workspace_id", None)
    if not workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current admin has no workspace assigned",
        )
    return int(workspace_id)
