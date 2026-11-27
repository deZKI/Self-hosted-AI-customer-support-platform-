"""Импорт всех ORM-моделей для полноты Base.metadata (Alembic и приложение).

Импортировать один раз при старте. Бизнес-логики здесь быть не должно.
"""

from app.modules.workspaces.exports import (
    Workspace,
    WorkspaceQuota,
)
from app.modules.users.exports import AdminUser
from app.modules.agents.exports import (
    Agent,
    AgentMember,
    Procedure,
)
from app.modules.knowledge.exports import (
    KnowledgeBase,
    KbDocument,
    KbChunk,
    URLSource,
    QaItem,
)
from app.modules.chat.exports import (
    ChatSession,
    ChatMessage,
    ChatAttachment,
    ReplyMacro,
)
from app.modules.leads.exports import Lead
from app.modules.webhooks.exports import (
    Webhook,
    WebhookDelivery,
)

__all__ = [
    "Workspace",
    "WorkspaceQuota",
    "AdminUser",
    "Agent",
    "AgentMember",
    "Procedure",
    "KnowledgeBase",
    "KbDocument",
    "KbChunk",
    "URLSource",
    "QaItem",
    "ChatSession",
    "ChatMessage",
    "ChatAttachment",
    "ReplyMacro",
    "Lead",
    "Webhook",
    "WebhookDelivery",
]
