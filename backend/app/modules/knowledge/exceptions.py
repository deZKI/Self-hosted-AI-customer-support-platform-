"""Доменные исключения модуля Knowledge.

HTTP-слой мапит их в status codes; сервисы не зависят от FastAPI.
"""

from __future__ import annotations


class KnowledgeError(Exception):
    """Базовая ошибка Knowledge."""


class KnowledgeBaseNotFound(KnowledgeError):
    """KB отсутствует или вне workspace."""


class KnowledgeBaseBoundError(KnowledgeError):
    """KB привязана к агенту — операция запрещена."""


class KnowledgeBaseLockedError(KnowledgeError):
    """Конфиг embedding заблокирован или идёт reset."""


class EmbeddingConfigError(KnowledgeError):
    """Некорректный или недоступный embedding-провайдер."""


class KnowledgeConflictError(KnowledgeError):
    """Конфликт уникальности / квоты / гонки."""
