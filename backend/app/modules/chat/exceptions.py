"""Доменные исключения модуля Chat.

HTTP-слой мапит их в status codes; сервисы по возможности не зависят от FastAPI.
"""

from __future__ import annotations


class ChatError(Exception):
    """Базовая ошибка Chat."""


class SessionNotFound(ChatError):
    """Сессия отсутствует или вне области видимости."""


class AttachmentError(ChatError):
    """Ошибка загрузки / разбора вложения."""
