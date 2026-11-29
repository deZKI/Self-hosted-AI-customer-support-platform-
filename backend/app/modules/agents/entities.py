"""Сущности agents (представления ресурсов API)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

# Дефолт совпадает с chat.answer_quality.DEFAULT_RATE_LIMIT_REPLY (без импорта chat).
_DEFAULT_RESTRICTED_REPLY = (
    "Сейчас я не могу ответить. Попробуйте позже или свяжитесь с поддержкой."
)


# ========== Схемы управления agent ==========


class AgentConfig(BaseModel):
    """Конфигурация Agent"""

    id: str
    workspace_id: Optional[int] = None
    name: str
    description: Optional[str] = None
    avatar: Optional[str] = None
    system_prompt: str
    model: str
    temperature: float = Field(..., ge=0, le=2)
    max_tokens: int = Field(..., ge=1, le=4096)
    api_key_set: bool = Field(
        default=False, description="Whether API key is configured"
    )
    api_key_masked: Optional[str] = Field(
        None, description="Masked API key (sk-***...abc)"
    )
    api_base: Optional[str] = None
    provider_type: Optional[
        Literal[
            "openai",
            "openai_native",
            "google",
            "anthropic",
            "xai",
            "openrouter",
            "zai",
            "deepseek",
            "volcengine",
            "tencentcloud",
            "moonshot",
            "aliyun_bailian",
            "siliconflow",
            "yandex",
        ]
    ] = Field("openai", description="AI provider type")
    azure_endpoint: Optional[str] = Field(None, description="Azure OpenAI endpoint URL")
    azure_deployment_name: Optional[str] = Field(
        None, description="Azure deployment name"
    )
    azure_api_version: Optional[str] = Field(
        "2023-12-01-preview", description="Azure API version"
    )
    anthropic_version: Optional[str] = Field(
        "2023-06-01", description="Anthropic API version"
    )
    google_project_id: Optional[str] = Field(None, description="Google project ID")
    google_region: Optional[str] = Field(None, description="Google region")
    provider_config: Optional[Dict[str, Any]] = Field(
        None,
        description="Provider-specific configuration (e.g. folder_id for YandexGPT)",
    )
    configuration_error: Optional[str] = Field(
        None,
        description="Non-fatal configuration problem (e.g. invalid custom embedding base); present only when the backend degraded gracefully so the admin can fix it",
    )
    crawl_max_depth: int = Field(
        default=2, ge=0, le=5, description="Crawl depth for site crawling"
    )
    crawl_max_pages: int = Field(
        default=20, ge=1, le=500, description="Max pages for site crawling"
    )
    top_k: int = Field(..., ge=1, le=20)
    similarity_threshold: float = Field(..., ge=0, le=1)
    enable_context: bool = Field(
        default=False, description="Enable conversation context"
    )
    enable_auto_fetch: bool = Field(
        default=False, description="Enable automatic URL fetching"
    )
    url_fetch_interval_days: int = Field(
        default=7, ge=1, le=30, description="URL fetch interval in days"
    )
    rate_limit_per_minute: int = Field(
        default=20, ge=0, description="Rate limit per minute (0 = unlimited)"
    )
    restricted_reply: Optional[str] = Field(
        default=_DEFAULT_RESTRICTED_REPLY,
        description="Fallback reply when service is restricted (rate limit, AI failure, etc.)",
    )
    last_error_code: Optional[str] = None
    last_error_message: Optional[str] = None
    last_error_at: Optional[str] = None
    persona_type: Optional[str] = Field(
        default="general",
        description="Persona type: general, customer-service, sales, custom",
    )
    widget_title: Optional[str] = Field(default="AI-ассистент", description="Widget title")
    widget_color: Optional[str] = Field(
        default="#06B6D4", description="Widget theme color"
    )
    allowed_widget_origins: List[str] = Field(
        default_factory=list, description="Allowed widget embed origins"
    )
    welcome_message: Optional[str] = Field(None, description="Widget welcome message")
    history_days: int = Field(default=30, description="Chat history retention days")
    is_active: bool
    deleted_at: Optional[datetime] = None
    purge_after: Optional[datetime] = None
    status: Optional[str] = None
    url_count: int = 0
    file_count: int = 0
    active_session_count: int = 0
    visitor_count: int = 0
    created_at: datetime
    updated_at: Optional[datetime] = None
    kb_id: Optional[str] = Field(None, description="Bound knowledge base ID (optional)")
    kb_name: Optional[str] = Field(None, description="Name of the bound knowledge base")
    kb_status: Optional[str] = Field(
        None, description="Status of the bound knowledge base (active/resetting/error)"
    )
    fixed_facts: Optional[str] = Field(
        None,
        description="Operator-written facts injected on every message, above KB chunks (#39)",
    )
    business_hours: Optional[Dict[str, Any]] = Field(
        None,
        description="{\"timezone\": IANA, \"schedule\": [{\"day\": 0-6, \"start\": min, \"end\": min}]} (#43)",
    )
    away_message: Optional[str] = Field(
        None, description="Widget copy shown outside business hours (#43)"
    )
    # #41 — disclosure и контракт prechat. `ai_disclosure` виджет показывает
    # дословно; `prechat_mode` — off | optional | required.
    ai_disclosure: Optional[str] = Field(
        None, description="AI disclosure line rendered by the widget (#41)"
    )
    prechat_mode: str = Field(
        "off", description="off | optional | required prechat form (#41)"
    )
    # #60 — третий источник ответа. Два значения; `off` — безопасный default при
    # апгрейде, чтобы существующий деплой ничего не менял.
    fallback_mode: Optional[Literal["off", "keyword"]] = Field(
        "off", description="off | keyword (#60)"
    )
    # --- #40: install surface ----------------------------------------------
    # Regex по `location.pathname`; совпадение — виджет не монтируется.
    excluded_paths: List[str] = Field(
        default_factory=list, description="Path regexes where the widget does not mount (#40)"
    )
    display_mode: str = Field(
        "bubble", description="bubble | inline | iframe (#40)"
    )
    inline_container: Optional[str] = Field(
        None, description="CSS selector the inline/iframe modes mount into (#40)"
    )
    starters: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="[{'label', 'action': 'message'|'link', 'value', 'path'}] (#40)",
    )
    widget_cards: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Entry-screen cards: [{'heading', 'text', 'chat'|'kb_search'|'form'}] (#40)",
    )
    traffic_percentage: int = Field(
        100, ge=0, le=100, description="Share of visitors that get the widget (#40)"
    )
    # --- #47: исходящие webhooks ------------------------------------------
    webhook_url: Optional[str] = Field(
        None, max_length=1000, description="Endpoint that receives integration events"
    )
    webhook_secret_set: bool = Field(
        False,
        description="Whether a signing secret is stored (the secret itself never is)",
    )
    # --- #46: подписанная identity посетителя -----------------------------
    identity_secret_set: bool = Field(
        False,
        description="Whether an HMAC identity secret is stored (never returned)",
    )

    model_config = ConfigDict(from_attributes=True)




class AgentMemberItem(BaseModel):
    id: int
    email: str
    name: str
    is_active: bool
    role: str
    member_role: str



class ProcedureStep(BaseModel):
    """Один шаг; `requires_action` — capability канала.

    Намеренно свободная строка, не `Literal`: оператор может оставить шаг с
    `phone`, которого сегодня нет ни в одном канале. Runtime пропускает всю
    procedure, а значение должно пережить round trip — решение видно, а не 422 при записи.
    """

    text: str = Field(..., min_length=1)
    requires_action: Optional[str] = None



class ProcedurePayload(BaseModel):
    """Procedure как хранится и отдаётся."""

    id: str
    agent_id: str
    name: str
    steps: List[ProcedureStep] = Field(default_factory=list)
    enabled: bool = True
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

