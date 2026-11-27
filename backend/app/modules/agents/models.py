import uuid
from datetime import datetime, timezone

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
    Float,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.core.database import Base
from app.core.config import DEFAULT_AGENT_MAX_TOKENS, DEFAULT_AGENT_SIMILARITY_THRESHOLD
from app.core.constants import DEFAULT_WIDGET_COLOR


def _default_agent_system_prompt() -> str:
    """SQLAlchemy insert default — text from agents/prompts/default.md."""
    from app.modules.agents.prompt_templates import load_default_system_prompt

    return load_default_system_prompt()


class Agent(Base):
    """Agent模型"""

    __tablename__ = "agents"

    id = Column(
        String(50), primary_key=True, default=lambda: f"agt_{uuid.uuid4().hex[:12]}"
    )
    workspace_id = Column(
        Integer, ForeignKey("workspaces.id"), nullable=False, index=True
    )

    # 基本信息
    name = Column(String(100), nullable=False, default="AI Agent")
    description = Column(Text, nullable=True)
    avatar = Column(String(500), nullable=True)

    # LLM-конфиг (default.md при создании без явного system_prompt).
    system_prompt = Column(
        Text, nullable=False, default=_default_agent_system_prompt
    )
    model = Column(String(100), nullable=False, default="gpt-4o-mini")
    temperature = Column(Float, nullable=False, default=0.7)
    max_tokens = Column(Integer, nullable=False, default=DEFAULT_AGENT_MAX_TOKENS)

    # API配置
    api_key = Column(String(500), nullable=True)
    api_base = Column(String(500), nullable=True, default="https://api.openai.com/v1")

    # AI服务商配置
    provider_type = Column(
        SQLEnum(
            "openai",
            "openai_native",
            "google",
            "anthropic",
            "xai",
            "openrouter",
            "zai",
            "deepseek",
            "volcengine",
            "moonshot",
            "aliyun_bailian",
            "siliconflow",
            "tencentcloud",
            "yandex",
            name="llm_provider",
        ),
        nullable=True,
        default="openai",
    )

    # Azure OpenAI特定配置
    azure_endpoint = Column(String(500), nullable=True)
    azure_deployment_name = Column(String(100), nullable=True)
    azure_api_version = Column(String(20), nullable=True)

    # Anthropic特定配置
    anthropic_version = Column(String(20), nullable=True, default="2023-06-01")

    # Google特定配置
    google_project_id = Column(String(100), nullable=True)
    google_region = Column(String(50), nullable=True)

    # 通用提供商配置
    provider_config = Column(JSON, nullable=True)

    # URL抓取配置
    crawl_max_depth = Column(Integer, nullable=False, default=2)  # 全站爬取深度
    crawl_max_pages = Column(Integer, nullable=False, default=20)  # 全站爬取最大页面数
    url_fetch_interval_days = Column(
        Integer, nullable=False, default=7
    )  # URL自动抓取间隔（天）
    enable_auto_fetch = Column(
        Boolean, nullable=False, default=False
    )  # 是否启用自动抓取

    # 检索配置
    top_k = Column(Integer, nullable=False, default=8)
    similarity_threshold = Column(
        Float, nullable=False, default=DEFAULT_AGENT_SIMILARITY_THRESHOLD
    )
    enable_context = Column(Boolean, nullable=False, default=False)

    # AI对话限制配置
    rate_limit_per_minute = Column(
        Integer, nullable=False, default=20
    )  # 每分钟对话限制（0表示不限制）
    restricted_reply = Column(
        Text,
        nullable=True,
        default="Извините, сервис временно ограничен. Попробуйте позже.",
    )  # автоответ (лимит, сбой AI и т.п.)
    last_error_code = Column(String(50), nullable=True)
    last_error_message = Column(Text, nullable=True)
    last_error_at = Column(DateTime(timezone=True), nullable=True)
    allowed_widget_origins = Column(JSON, nullable=True, default=None)

    # 人设类型
    persona_type = Column(
        String(20), nullable=False, default="general"
    )  # general, customer-service, sales, custom

    # Widget 配置
    widget_title = Column(String(100), nullable=True, default="AI-ассистент")
    # One default, defined once in constants.py: the console accent
    # (hsl(48 96% 49%) == #F9CA02, frontend/src/index.css).
    widget_color = Column(String(20), nullable=True, default=DEFAULT_WIDGET_COLOR)
    welcome_message = Column(
        Text, nullable=True, default="Здравствуйте! Чем могу помочь?"
    )
    history_days = Column(Integer, nullable=False, default=30)

    # --- Widget install surface (#40) --------------------------------------
    # Regular expressions matched against location.pathname; a match means the
    # widget renders nothing on that page.
    excluded_paths = Column(JSON, nullable=True, default=None)
    # bubble | inline | iframe
    display_mode = Column(String(20), nullable=False, default="bubble")
    # CSS selector the inline/iframe modes mount into. Null = the widget's own
    # default (`#basjoo-chat`).
    inline_container = Column(String(200), nullable=True, default=None)
    # [{"label", "action": "message"|"link", "value", "path"}]  — `path` is an
    # optional regex that scopes the starter to one page.
    starters = Column(JSON, nullable=True, default=None)
    # Home-screen cards: [{"heading", "text", "action": "chat"|"kb-search"|"link", "value"}]
    widget_cards = Column(JSON, nullable=True, default=None)
    # Percentage of visitors (0-100) that get the widget; sticky per visitor.
    traffic_percentage = Column(Integer, nullable=False, default=100)

    # --- Conversation policy (#43, #41) ------------------------------------
    # {"timezone": "Asia/Shanghai", "schedule": [{"day": 0, "start": 540, "end": 1080}]}
    # Absent = always online. Resolved with zoneinfo, never a fixed offset.
    business_hours = Column(JSON, nullable=True, default=None)
    away_message = Column(Text, nullable=True)
    # One line rendered in the widget's conversation chrome, verbatim (the text
    # is operator-authored and is never translated; only the label around it
    # is). Absent = nothing rendered.
    ai_disclosure = Column(Text, nullable=True)
    # "off" | "optional" | "required" (#41). Anything else reads as "off".
    prechat_mode = Column(String(20), nullable=False, default="off")

    # --- Answer control (#39) ---------------------------------------------
    # Operator-written facts that outrank retrieved chunks and are injected on
    # every message, capped at 6 passages.
    fixed_facts = Column(Text, nullable=True)

    # --- Scripted keyword fallback (#60) ----------------------------------
    # "off" | "keyword". Default "off" so an upgrade changes nothing. Anything
    # unrecognised (including the retired #44 values) reads as "off".
    fallback_mode = Column(String(20), nullable=False, default="off")

    # --- Signed visitor identity (#46) ------------------------------------
    # Fernet-encrypted HMAC secret. Absent = today's anonymous-only behaviour.
    identity_secret = Column(String(500), nullable=True)

    # --- Outbound webhooks (#47) ------------------------------------------
    # Where integration events are POSTed. Absent = nothing is ever queued.
    webhook_url = Column(String(1000), nullable=True)
    # Fernet-encrypted HMAC secret used for `X-Basjoo-Signature`; never returned.
    webhook_secret = Column(String(500), nullable=True)

    # 状态
    is_active = Column(Boolean, default=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True, index=True)
    purge_after = Column(DateTime(timezone=True), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # One KB binds to at most one agent. Nullable: an agent may have no KB.
    # ON DELETE SET NULL clears the pointer when the KB is removed, including
    # a soft-deleted agent that must not block that delete.
    kb_id = Column(
        String(36),
        ForeignKey("knowledge_bases.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
        index=True,
    )

    # 关系
    workspace = relationship("Workspace", back_populates="agents")
    chat_sessions = relationship(
        "ChatSession", back_populates="agent", cascade="all, delete-orphan"
    )
    members = relationship(
        "AgentMember", back_populates="agent", cascade="all, delete-orphan"
    )
    knowledge_base = relationship("KnowledgeBase", back_populates="agent")

class AgentMember(Base):
    """Per-agent admin membership."""

    __tablename__ = "agent_members"

    id = Column(Integer, primary_key=True, index=True)
    agent_id = Column(String(50), ForeignKey("agents.id"), nullable=False, index=True)
    admin_user_id = Column(
        Integer, ForeignKey("admin_users.id"), nullable=False, index=True
    )
    role = Column(String(50), default="admin", nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    agent = relationship("Agent", back_populates="members")
    admin_user = relationship("AdminUser", back_populates="agent_members")

    __table_args__ = (
        UniqueConstraint("agent_id", "admin_user_id", name="uq_agent_member_admin"),
    )

class Procedure(Base):
    """An ordered, human-written list of steps the bot follows, one per turn."""

    __tablename__ = "procedures"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    agent_id = Column(String(50), ForeignKey("agents.id"), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    # [{"text": "...", "requires_action": "link" | "form" | null}]
    steps = Column(JSON, nullable=False, default=list)
    enabled = Column(Boolean, nullable=False, default=True)
    # Microsecond precision on purpose: "the first enabled procedure" is ordered
    # by `created_at`, and SQLite's CURRENT_TIMESTAMP only resolves to the second,
    # so two procedures written in the same second would tie. The server default
    # still covers raw-SQL inserts (migrations, fixtures).
    created_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=func.now(),
    )

