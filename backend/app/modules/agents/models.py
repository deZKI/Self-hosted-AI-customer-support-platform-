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
    """Дефолт при INSERT в SQLAlchemy — текст из agents/prompts/default.md."""
    from app.modules.agents.prompt_templates import load_default_system_prompt

    return load_default_system_prompt()


class Agent(Base):
    """Модель Agent"""

    __tablename__ = "agents"

    id = Column(
        String(50), primary_key=True, default=lambda: f"agt_{uuid.uuid4().hex[:12]}"
    )
    workspace_id = Column(
        Integer, ForeignKey("workspaces.id"), nullable=False, index=True
    )

    # Базовые поля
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

    # Настройки API
    api_key = Column(String(500), nullable=True)
    api_base = Column(String(500), nullable=True, default="https://api.openai.com/v1")

    # Провайдер LLM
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

    # Специфика Azure OpenAI
    azure_endpoint = Column(String(500), nullable=True)
    azure_deployment_name = Column(String(100), nullable=True)
    azure_api_version = Column(String(20), nullable=True)

    # Специфика Anthropic
    anthropic_version = Column(String(20), nullable=True, default="2023-06-01")

    # Специфика Google
    google_project_id = Column(String(100), nullable=True)
    google_region = Column(String(50), nullable=True)

    # Общие настройки провайдера
    provider_config = Column(JSON, nullable=True)

    # Настройки fetch URL
    crawl_max_depth = Column(Integer, nullable=False, default=2)  # Глубина crawl сайта
    crawl_max_pages = Column(Integer, nullable=False, default=20)  # Макс. число страниц crawl
    url_fetch_interval_days = Column(
        Integer, nullable=False, default=7
    )  # Интервал авто-fetch URL (дни)
    enable_auto_fetch = Column(
        Boolean, nullable=False, default=False
    )  # Включён ли авто-fetch

    # Настройки retrieval
    top_k = Column(Integer, nullable=False, default=8)
    similarity_threshold = Column(
        Float, nullable=False, default=DEFAULT_AGENT_SIMILARITY_THRESHOLD
    )
    enable_context = Column(Boolean, nullable=False, default=False)

    # Лимиты AI-диалога
    rate_limit_per_minute = Column(
        Integer, nullable=False, default=20
    )  # Лимит диалогов в минуту (0 = без лимита)
    restricted_reply = Column(
        Text,
        nullable=True,
        default="Извините, сервис временно ограничен. Попробуйте позже.",
    )  # автоответ (лимит, сбой AI и т.п.)
    last_error_code = Column(String(50), nullable=True)
    last_error_message = Column(Text, nullable=True)
    last_error_at = Column(DateTime(timezone=True), nullable=True)
    allowed_widget_origins = Column(JSON, nullable=True, default=None)

    # Тип персоны
    persona_type = Column(
        String(20), nullable=False, default="general"
    )  # general, customer-service, sales, custom

    # Настройки Widget
    widget_title = Column(String(100), nullable=True, default="AI-ассистент")
    # Дефолт акцента консоли — один раз в constants.py
    # (hsl(48 96% 49%) == #F9CA02, frontend/src/index.css).
    widget_color = Column(String(20), nullable=True, default=DEFAULT_WIDGET_COLOR)
    welcome_message = Column(
        Text, nullable=True, default="Здравствуйте! Чем могу помочь?"
    )
    history_days = Column(Integer, nullable=False, default=30)

    # --- Widget install surface (#40) --------------------------------------
    # regex по location.pathname; совпадение — виджет не рендерится на странице.
    excluded_paths = Column(JSON, nullable=True, default=None)
    # bubble | inline | iframe
    display_mode = Column(String(20), nullable=False, default="bubble")
    # CSS-селектор для inline/iframe; null — дефолт виджета (`#basjoo-chat`).
    inline_container = Column(String(200), nullable=True, default=None)
    # [{"label", "action": "message"|"link", "value", "path"}]  — `path` is an
    # опциональный regex — starter только на одной странице.
    starters = Column(JSON, nullable=True, default=None)
    # карточки home-screen: [{"heading", "text", "action": "chat"|"kb-search"|"link", "value"}]
    widget_cards = Column(JSON, nullable=True, default=None)
    # Доля посетителей (0–100) с виджетом; закреплено за visitor.
    traffic_percentage = Column(Integer, nullable=False, default=100)

    # --- Conversation policy (#43, #41) ------------------------------------
    # {"timezone": "Asia/Shanghai", "schedule": [{"day": 0, "start": 540, "end": 1080}]}
    # Нет поля = всегда online; zoneinfo, не фиксированный offset.
    business_hours = Column(JSON, nullable=True, default=None)
    away_message = Column(Text, nullable=True)
    # Одна строка в chrome диалога, verbatim (текст оператора, без перевода на сервере).
    ai_disclosure = Column(Text, nullable=True)
    # "off" | "optional" | "required" (#41). Anything else reads as "off".
    prechat_mode = Column(String(20), nullable=False, default="off")

    # --- Answer control (#39) ---------------------------------------------
    # Факты оператора выше retrieval; на каждое сообщение, макс. 6 пассажей.
    fixed_facts = Column(Text, nullable=True)

    # --- Scripted keyword fallback (#60) ----------------------------------
    # "off" | "keyword"; дефолт "off"; неизвестное (вкл. legacy #44) → "off".
    fallback_mode = Column(String(20), nullable=False, default="off")

    # --- Signed visitor identity (#46) ------------------------------------
    # Fernet HMAC-секрет; нет — только анонимное поведение.
    identity_secret = Column(String(500), nullable=True)

    # --- Outbound webhooks (#47) ------------------------------------------
    # URL для POST интеграционных событий; нет — очередь не создаётся.
    webhook_url = Column(String(1000), nullable=True)
    # Fernet-секрет для `X-Basjoo-Signature`; в API не возвращается.
    webhook_secret = Column(String(500), nullable=True)

    # Статус
    is_active = Column(Boolean, default=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True, index=True)
    purge_after = Column(DateTime(timezone=True), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Одна KB — максимум один агент; nullable. ON DELETE SET NULL при удалении KB,
    # в т.ч. чтобы soft-delete агента не блокировал удаление KB.
    kb_id = Column(
        String(36),
        ForeignKey("knowledge_bases.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
        index=True,
    )

    # Связи
    workspace = relationship("Workspace", back_populates="agents")
    chat_sessions = relationship(
        "ChatSession", back_populates="agent", cascade="all, delete-orphan"
    )
    members = relationship(
        "AgentMember", back_populates="agent", cascade="all, delete-orphan"
    )
    knowledge_base = relationship("KnowledgeBase", back_populates="agent")

    # --- поведение агента (без БД / внешних API) --------------------------------

    FALLBACK_MODE_OFF = "off"
    FALLBACK_MODE_KEYWORD = "keyword"
    _FALLBACK_MODES = frozenset({FALLBACK_MODE_OFF, FALLBACK_MODE_KEYWORD})

    def resolved_fallback_mode(self) -> str:
        """Читает ``fallback_mode``; NULL / пустое / legacy → ``off``.

        Единый reader для решений о scripted keyword. Неизвестные значения
        (в т.ч. legacy ``llm``, ``llm_then_keyword``) → ``off``.
        """
        raw = getattr(self, "fallback_mode", None)
        if not isinstance(raw, str):
            return self.FALLBACK_MODE_OFF
        normalised = raw.strip().lower()
        return (
            normalised
            if normalised in self._FALLBACK_MODES
            else self.FALLBACK_MODE_OFF
        )

    @property
    def keyword_mode_enabled(self) -> bool:
        """True, если keyword-fallback явно включён оператором."""
        return self.resolved_fallback_mode() == self.FALLBACK_MODE_KEYWORD

    def wants_keyword_fallback(self) -> bool:
        """Алиас ``keyword_mode_enabled`` для call-sites scripted path."""
        return self.keyword_mode_enabled

    @property
    def is_deleted(self) -> bool:
        """Soft-delete: ``deleted_at`` проставлен."""
        return getattr(self, "deleted_at", None) is not None

    @property
    def is_live(self) -> bool:
        """Публично доступен: активен и не soft-deleted."""
        return bool(getattr(self, "is_active", False)) and not self.is_deleted

class AgentMember(Base):
    """Членство админа в агенте."""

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
    """Упорядоченные шаги, которые бот выполняет по одному за ход."""

    __tablename__ = "procedures"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    agent_id = Column(String(50), ForeignKey("agents.id"), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    # [{"text": "...", "requires_action": "link" | "form" | null}]
    steps = Column(JSON, nullable=False, default=list)
    enabled = Column(Boolean, nullable=False, default=True)
    # Микросекунды: порядок «первая процедура» по `created_at`; SQLite — только секунда.
    # server default покрывает raw SQL (миграции, фикстуры).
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

