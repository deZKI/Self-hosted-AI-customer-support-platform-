"""Wire-схемы agents (request/response)."""

from __future__ import annotations

import unicodedata
from typing import Any, Dict, List, Literal, Optional

from pydantic import AliasChoices, BaseModel, Field, field_validator

from app.modules.agents.entities import (
    AgentConfig,
    AgentMemberItem,
    ProcedurePayload,
    ProcedureStep,
)
from app.common import normalize_widget_origin, validate_safe_ingest_url

AGENT_NAME_MAX_DISPLAY_WIDTH = 12


def agent_name_display_width(value: str) -> int:
    return sum(
        2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in value
    )


def validate_agent_name(value: Any) -> Any:
    if value is None or not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        raise ValueError("Agent name cannot be empty")
    width = agent_name_display_width(stripped)
    if width > AGENT_NAME_MAX_DISPLAY_WIDTH:
        raise ValueError(
            f"Agent name must be at most {AGENT_NAME_MAX_DISPLAY_WIDTH} display units "
            "(12 ASCII characters or 6 Chinese characters)"
        )
    return stripped



class AgentUpdateRequest(BaseModel):
    """Обновление конфигурации Agent"""

    name: Optional[str] = Field(None, min_length=1, max_length=12)

    @field_validator("name", mode="before")
    @classmethod
    def validate_name(cls, value: Any) -> Any:
        return validate_agent_name(value)

    description: Optional[str] = Field(None, max_length=200)
    avatar: Optional[str] = Field(None, max_length=500)
    system_prompt: Optional[str] = Field(None, min_length=1)
    model: Optional[str] = Field(None, min_length=1)
    temperature: Optional[float] = Field(None, ge=0, le=2)
    max_tokens: Optional[int] = Field(None, ge=1, le=8192)
    api_key: Optional[str] = Field(None, min_length=0)
    api_base: Optional[str] = Field(None, min_length=1)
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
    ] = Field(None, description="AI provider type")
    azure_endpoint: Optional[str] = Field(None, description="Azure OpenAI endpoint URL")
    azure_deployment_name: Optional[str] = Field(
        None, description="Azure deployment name"
    )
    azure_api_version: Optional[str] = Field(None, description="Azure API version")
    anthropic_version: Optional[str] = Field(None, description="Anthropic API version")
    google_project_id: Optional[str] = Field(None, description="Google project ID")
    google_region: Optional[str] = Field(None, description="Google region")
    provider_config: Optional[Dict[str, Any]] = Field(
        None,
        description="Provider-specific configuration (e.g. folder_id for YandexGPT)",
    )
    crawl_max_depth: Optional[int] = Field(
        None, ge=0, le=5, description="Crawl depth for site crawling"
    )
    crawl_max_pages: Optional[int] = Field(
        None, ge=1, le=500, description="Max pages for site crawling"
    )
    top_k: Optional[int] = Field(None, ge=1, le=20)
    similarity_threshold: Optional[float] = Field(
        None, ge=0, le=1, description="Minimum similarity score for retrieval results"
    )
    enable_context: Optional[bool] = Field(
        None, description="Enable conversation context"
    )
    enable_auto_fetch: Optional[bool] = Field(
        None, description="Enable automatic URL fetching"
    )
    url_fetch_interval_days: Optional[int] = Field(
        None, ge=1, le=30, description="URL fetch interval in days"
    )
    rate_limit_per_minute: Optional[int] = Field(
        None,
        ge=0,
        description="Rate limit per minute (0 = unlimited)",
        validation_alias=AliasChoices("rate_limit_per_minute", "rate_limit_per_hour"),
    )
    restricted_reply: Optional[str] = Field(
        None, description="Fallback reply when service is restricted"
    )
    persona_type: Optional[str] = Field(
        None, description="Persona type: general, customer-service, sales, custom"
    )
    widget_title: Optional[str] = Field(
        None, max_length=100, description="Widget title"
    )
    widget_color: Optional[str] = Field(
        None, max_length=20, description="Widget theme color"
    )
    allowed_widget_origins: Optional[List[str]] = Field(
        None, description="Allowed widget embed origins"
    )
    welcome_message: Optional[str] = Field(None, description="Widget welcome message")
    history_days: Optional[int] = Field(
        None, ge=1, le=365, description="Chat history retention days"
    )
    fixed_facts: Optional[str] = Field(
        None, description="Operator-written facts injected above KB chunks (#39)"
    )
    business_hours: Optional[Dict[str, Any]] = Field(
        None,
        description="Business hours JSON: timezone + per-weekday minute ranges (#43)",
    )
    away_message: Optional[str] = Field(
        None, description="Widget copy shown outside business hours (#43)"
    )
    # #41 — disclosure + prechat. Пустой `ai_disclosure` очищает поле.
    ai_disclosure: Optional[str] = Field(
        None,
        max_length=500,
        description="AI disclosure line rendered verbatim by the widget (#41)",
    )
    prechat_mode: Optional[Literal["off", "optional", "required"]] = Field(
        None, description="Prechat form policy: off | optional | required (#41)"
    )
    # #60 — выбор оператора источника ответа, когда модель не может ответить.
    fallback_mode: Optional[Literal["off", "keyword"]] = Field(
        None, description="off | keyword (#60)"
    )
    # --- #40: install surface ----------------------------------------------
    excluded_paths: Optional[List[str]] = Field(
        None, description="Path regexes where the widget must not mount (#40)"
    )
    display_mode: Optional[Literal["bubble", "inline", "iframe"]] = Field(
        None, description="bubble | inline | iframe (#40)"
    )
    inline_container: Optional[str] = Field(
        None, max_length=200, description="CSS selector for the inline/iframe mount (#40)"
    )
    starters: Optional[List[Dict[str, Any]]] = Field(
        None,
        description="[{'label', 'action': 'message'|'link', 'value', 'path'}] (#40)",
    )
    widget_cards: Optional[List[Dict[str, Any]]] = Field(
        None,
        description="Entry-screen cards: [{'heading', 'text', 'chat'|'kb_search'|'form'}] (#40)",
    )
    traffic_percentage: Optional[int] = Field(
        None, ge=0, le=100, description="Share of visitors that get the widget (#40)"
    )
    # #47: endpoint доставки и HMAC-секрет подписи (шифрование at rest).
    webhook_url: Optional[str] = Field(
        None, max_length=1000, description="Endpoint that receives integration events"
    )
    webhook_secret: Optional[str] = Field(
        None, max_length=500, description="HMAC signing secret (encrypted at rest)"
    )
    # #46: HMAC-ключ, которым host page подписывает email посетителя. Write-only —
    # пустая строка очищает (как `api_key`), payload только `identity_secret_set`.
    # Без секрета анонимный путь посетителя без изменений.
    identity_secret: Optional[str] = Field(
        None,
        max_length=500,
        description="HMAC secret for signed visitor identities (encrypted at rest)",
    )

    @field_validator("webhook_url")
    @classmethod
    def validate_webhook_url(cls, url: Optional[str]) -> Optional[str]:
        if url is None:
            return None
        candidate = url.strip()
        if not candidate:
            return None
        return validate_safe_ingest_url(candidate)

    @field_validator("allowed_widget_origins")
    @classmethod
    def validate_allowed_widget_origins(
        cls, origins: Optional[List[str]]
    ) -> Optional[List[str]]:
        if origins is None:
            return None

        normalized_origins: List[str] = []
        seen_origins = set()
        for origin in origins:
            normalized_origin = normalize_widget_origin(origin)
            if normalized_origin in seen_origins:
                continue
            seen_origins.add(normalized_origin)
            normalized_origins.append(normalized_origin)

        return normalized_origins




class AgentCreateRequest(BaseModel):
    """Создание Agent"""

    name: str = Field(..., min_length=1, max_length=12)
    description: str | None = Field(None, max_length=200)

    @field_validator("name", mode="before")
    @classmethod
    def validate_name(cls, value: Any) -> Any:
        return validate_agent_name(value)

    system_prompt: str | None = Field(None, min_length=1)
    persona_type: str | None = "general"
    widget_title: str | None = Field(None, max_length=100)
    welcome_message: str | None = None




class AgentListResponse(BaseModel):
    """Список Agent"""

    agents: list[AgentConfig]
    total: int




class AgentMemberCreateRequest(BaseModel):
    """Добавление участника к агенту"""

    email: str
    name: str | None = None
    password: str | None = None
    role: Literal["admin", "support"] = "support"




class AgentMemberListResponse(BaseModel):
    members: list[AgentMemberItem]
    total: int




# ========== Схемы списка моделей ==========


class ModelsListRequest(BaseModel):
    """Запрос списка доступных моделей"""

    provider_type: Literal["openai_native", "google", "deepseek"] = Field(
        ..., description="AI provider type"
    )
    api_key: str | None = Field(None, description="API key (if not using saved key)")
    agent_id: str | None = Field(None, description="Agent ID (to use saved API key)")




class ModelsListResponse(BaseModel):
    """Ответ со списком моделей"""

    models: list[str] = Field(default_factory=list, description="Available models")



class ProcedureListResponse(BaseModel):
    """`GET /agents/{agent_id}/procedures`."""

    items: List[ProcedurePayload] = Field(default_factory=list)
    total: int = 0



class ProcedureCreateRequest(BaseModel):
    """Создать procedure."""

    name: str = Field(..., min_length=1, max_length=200)
    steps: List[ProcedureStep] = Field(default_factory=list)
    enabled: bool = True



class ProcedureUpdateRequest(BaseModel):
    """Частичное обновление procedure."""

    name: Optional[str] = Field(None, min_length=1, max_length=200)
    steps: Optional[List[ProcedureStep]] = None
    enabled: Optional[bool] = None



class FixedFactsResponse(BaseModel):
    """`PUT /agents/{agent_id}/fixed-facts`."""

    fixed_facts: Optional[str] = None



class FixedFactsRequest(BaseModel):
    """Факты оператора выше retrieved chunks."""

    fixed_facts: Optional[str] = None

