import uuid

from sqlalchemy import (
    Column,
    String,
    DateTime,
    Integer,
    Text,
    Boolean,
    ForeignKey,
    JSON,
    Enum as SQLEnum,
    Index,
    Float,
    text,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.core.database import Base


class ChatSession(Base):
    """聊天会话模型"""

    __tablename__ = "chat_sessions"

    id = Column(
        String(50), primary_key=True, default=lambda: f"sess_{uuid.uuid4().hex[:12]}"
    )
    agent_id = Column(String(50), ForeignKey("agents.id"), nullable=False, index=True)

    # 会话标识
    session_id = Column(
        String(100), nullable=False, index=True
    )  # 客户端提供的session_id
    locale = Column(String(10), nullable=True, default="ru-RU")

    # 访客信息
    # #46: a signed identity is `<email>:<hmac hex>` (254 + ':' + 64 <= 319), so
    # the column has to hold an address as well as the old anonymous random id.
    visitor_id = Column(String(320), nullable=True, index=True)  # 访客标识
    visitor_ip = Column(String(50), nullable=True)  # 访客 IP
    visitor_user_agent = Column(String(500), nullable=True)  # 访客浏览器信息
    visitor_country = Column(String(50), nullable=True)  # 访客国家
    visitor_region = Column(String(50), nullable=True)  # 访客省份/地区
    visitor_city = Column(String(50), nullable=True)  # 访客城市

    # 会话状态: active-活跃, taken_over-已接管, resolved-已解决, closed-已关闭, paused-已暂停(垃圾消息)
    status = Column(String(20), nullable=False, default="active", index=True)
    # #75 — who closed the session: `visitor` when the widget's End-chat action
    # did it, NULL for an idle-sweep / operator close. Informational only: the
    # operator's reopen route keeps working on every closed row.
    closed_by = Column(String(20), nullable=True)
    # Who is expected to answer: "ai" or "human". A single operator reply sets
    # mode="human" without touching `status`, so "human answered, bot still
    # available" is representable (#43).
    mode = Column(String(10), nullable=False, default="ai")
    # First human message time; NULL means the bot has answered everything.
    human_replied_at = Column(DateTime(timezone=True), nullable=True)
    # Set when a lead form was submitted from this session (#41). These are
    # operator metadata captured by the widget's prechat/offline form and are
    # NEVER part of the prompt handed to the model (asserted by
    # tests/test_prechat_isolation.py on the assembled message array).
    contact_email = Column(String(255), nullable=True)
    contact_name = Column(String(100), nullable=True)
    # Idempotency guard for the closing transcript email (#41).
    transcript_sent_at = Column(DateTime(timezone=True), nullable=True)
    # Active procedure + step pointer (#39).
    active_procedure_id = Column(String(36), nullable=True)
    procedure_step = Column(Integer, default=0)
    # Async classification (#45): filled ~30 min after the session goes quiet.
    topic = Column(String(100), nullable=True)
    sentiment = Column(String(20), nullable=True)
    outcome = Column(String(20), nullable=True)
    # Number of messages in this session that got an AI answer (spam-check
    # sampling counts turns, #44).
    ai_turn_count = Column(Integer, default=0)

    # 统计
    message_count = Column(Integer, default=0)
    total_tokens = Column(Integer, default=0)

    # 时间
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # 关系
    agent = relationship("Agent", back_populates="chat_sessions")
    messages = relationship(
        "ChatMessage", back_populates="session", cascade="all, delete-orphan"
    )
    attachments = relationship(
        "ChatAttachment", back_populates="session", cascade="all, delete-orphan"
    )

    # 索引
    __table_args__ = (
        Index(
            "uq_chat_sessions_active_session",
            "agent_id",
            "session_id",
            unique=True,
            postgresql_where=text("status != 'closed'"),
        ),
        Index("ix_chat_sessions_agent_session", "agent_id", "session_id"),
        Index("ix_chat_sessions_updated", "updated_at"),
    )

class ChatMessage(Base):
    """聊天消息模型"""

    __tablename__ = "chat_messages"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(
        String(50), ForeignKey("chat_sessions.id"), nullable=False, index=True
    )

    # 消息内容
    role = Column(
        SQLEnum("user", "assistant", "system", name="message_role"), nullable=False
    )
    content = Column(Text, nullable=False)

    # 发送者信息（用于区分人工和 Agent）
    sender_type = Column(String(20), nullable=True)  # 'agent', 'human'
    sender_id = Column(String(50), nullable=True)  # 管理员ID（人工发送时）

    # Answer quality (#42). Both nullable/defaulted so existing rows need no
    # backfill: confidence 0..1 from the retrieval score, is_unanswered set when
    # the answer was the fallback or nothing was retrieved for a real question.
    confidence = Column(Float, nullable=True)
    is_unanswered = Column(Boolean, nullable=False, default=False)
    # Thumbs vote (#41): -1 / 0 / +1, where 0 retracts. Stored on the visitor's
    # own message so the vote renders in the transcript's own context.
    rating = Column(Integer, nullable=True)
    # #60: how this answer was produced. `ai` for every model answer (today's
    # only value), `scripted` for a keyword-matched curated pair. Distinct from
    # `ChatSession.mode`, which says who is *expected* to answer.
    mode = Column(String(20), nullable=False, default="ai")
    # #60: what matched a `scripted` answer: `keyword`, or NULL for a miss / for
    # every `ai` turn. The transcript needs it to tell an FAQ hit from the
    # operator's apology — both are `mode="scripted"` and only one is an answer.
    matched_by = Column(String(20), nullable=True)

    # 引用来源
    sources = Column(
        JSON, nullable=True
    )  # [{"type": "url", "title": "...", "url": "...", "snippet": "..."}]

    # Token使用
    prompt_tokens = Column(Integer, nullable=True)
    completion_tokens = Column(Integer, nullable=True)

    # 时间
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # 关系
    session = relationship("ChatSession", back_populates="messages")

    # 索引
    __table_args__ = (
        Index("ix_chat_messages_session_created", "session_id", "created_at"),
    )

class ChatAttachment(Base):
    """One file a visitor attached to a chat turn (#71).

    The file itself lives on disk (``<CHAT_ATTACHMENTS_ROOT>/<session_id>/
    <id>_<safe filename>``); this row is the metadata and the parse result.
    ``text_content`` holds the extracted plain text for a document — it is
    prompt material, never rendered to a client. Images are stored only (no OCR
    this batch), so their ``text_content`` stays NULL.
    """

    __tablename__ = "chat_attachments"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = Column(
        String(50), ForeignKey("chat_sessions.id"), nullable=False, index=True
    )
    # No FK on purpose, same reason as ``QaItem.source_message_id``: an upload
    # is stored before its turn exists and must survive the message row being
    # pruned by history cleanup. NULL = not sent with a turn yet.
    message_id = Column(Integer, nullable=True)
    # image | document
    kind = Column(String(20), nullable=False, default="document")
    filename = Column(String(500), nullable=False)
    mime = Column(String(255), nullable=True)
    size_bytes = Column(Integer, nullable=False, default=0)
    # uploaded | parsed | failed
    status = Column(String(20), nullable=False, default="uploaded")
    text_content = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    session = relationship("ChatSession", back_populates="attachments")

class ReplyMacro(Base):
    """A saved reply an operator can drop into the composer (#74).

    Workspace-scoped, not agent-scoped: the same house-keeping answers serve
    every agent an operator runs. The 200/2500 character caps live in
    ``api.v1.schemas`` (the API contract) — ``body`` is ``Text`` so the row is
    never rejected by a database that counts bytes instead of characters.
    """

    __tablename__ = "reply_macros"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace_id = Column(
        Integer, ForeignKey("workspaces.id"), nullable=False, index=True
    )
    name = Column(String(200), nullable=False)
    body = Column(Text, nullable=False)
    # NULL for a macro whose author has since been deleted; the macro is still
    # the workspace's, so the row must not disappear with the account.
    created_by = Column(Integer, ForeignKey("admin_users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

