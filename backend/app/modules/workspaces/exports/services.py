"""Публичные сервисы модуля workspaces."""

from app.modules.workspaces.entities import QuotaInfo
from app.modules.workspaces.service import WorkspaceInfo, WorkspaceService

__all__ = [
    "QuotaInfo",
    "WorkspaceInfo",
    "WorkspaceService",
]
