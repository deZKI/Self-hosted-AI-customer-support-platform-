"""Сущности workspaces / quotas."""

from __future__ import annotations

from pydantic import BaseModel



# ========== Схемы квот ==========


class QuotaInfo(BaseModel):
    """Информация о квоте"""

    max_agents: int
    max_urls: int
    max_files: int
    max_total_text_mb: int
    used_agents: int
    used_urls: int
    used_files: int
    used_total_text_mb: float
    remaining_urls: int
    remaining_files: int

