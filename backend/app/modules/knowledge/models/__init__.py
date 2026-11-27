"""ORM-модели модуля Knowledge."""

from app.modules.knowledge.models.document import KbChunk, KbDocument
from app.modules.knowledge.models.knowledge_base import KnowledgeBase
from app.modules.knowledge.models.qa_item import QaItem
from app.modules.knowledge.models.url_source import URLSource

__all__ = [
    "KnowledgeBase",
    "KbDocument",
    "KbChunk",
    "URLSource",
    "QaItem",
]
