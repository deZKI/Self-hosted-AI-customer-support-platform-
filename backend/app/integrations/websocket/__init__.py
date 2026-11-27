"""Транспорт WebSocket / Redis pub-sub (без бизнес-событий Chat)."""

from app.integrations.websocket.admin import ConnectionManager, manager

__all__ = ["ConnectionManager", "manager"]

