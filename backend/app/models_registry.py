"""Import every ORM model so Base.metadata is complete for Alembic and the app.

Import this module once at startup. Do not put business logic here.
"""

from app.modules.workspaces.models import Workspace, WorkspaceQuota
from app.modules.users.models import AdminUser
from app.modules.agents.models import Agent, AgentMember, Procedure
from app.modules.knowledge.models import (
    KnowledgeBase,
    KbDocument,
    KbChunk,
    URLSource,
    QaItem,
    normalize_url,
    compute_content_hash,
    normalise_page_text,
    compute_item_hash,
)
from app.modules.chat.models import ChatSession, ChatMessage, ChatAttachment, ReplyMacro
from app.modules.leads.models import Lead
from app.modules.webhooks.models import Webhook, WebhookDelivery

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
    "normalize_url",
    "compute_content_hash",
    "normalise_page_text",
    "compute_item_hash",
]
