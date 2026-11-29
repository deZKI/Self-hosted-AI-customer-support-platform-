"""Публичные представления модуля users."""

from __future__ import annotations

# AdminPrincipal живёт в service.py рядом с UserService (контракт сервиса).
from app.modules.users.service import AdminPrincipal

__all__ = ["AdminPrincipal"]
