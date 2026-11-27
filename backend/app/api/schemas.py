"""Pydantic-схемы API v1"""

from pydantic import AliasChoices, BaseModel, Field, ConfigDict, field_validator
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime
from urllib.parse import urlsplit

from app.integrations.crawler.url_safety import validate_url_safe
from app.modules.chat.answer_quality import DEFAULT_RATE_LIMIT_REPLY

# #41 — контракт полей offline-формы в одном месте для теста и
# тех же лимитов, что enforce'ит схема.
LEAD_NAME_MAX_LENGTH = 100
LEAD_MESSAGE_MAX_LENGTH = 2000

# #71 — лимиты вложений в одном месте для схемы, upload
# маршрута и виджета (#74 macro — не константы, а Field ниже).

ATTACHMENT_MAX_FILES = 5
ATTACHMENT_MAX_FILE_BYTES = 5 * 1024 * 1024

# #74 — лимиты macro; экспорт для подсказок в консоли,
# API режет длиннее field-level 422.
MACRO_NAME_MAX_LENGTH = 200
MACRO_BODY_MAX_LENGTH = 2500


def is_plausible_email(value: str) -> bool:
    """Структурная проверка email только stdlib.

    Без `email-validator` и без pip на request path: один `@`, непустой local,
    домен с точкой, без пробелов.
    """
    if not isinstance(value, str):
        return False
    if len(value) > 255 or any(char.isspace() for char in value):
        return False
    local, at, domain = value.partition("@")
    if not at or not local or "@" in domain:
        return False
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    labels = domain.split(".")
    if len(labels) < 2 or any(not label for label in labels):
        return False
    # TLD только из цифр (`a@b.123`) — не домен.
    return not labels[-1].isdigit() and len(labels[-1]) >= 2



def normalize_widget_origin(origin: str) -> str:
    raw_origin = origin.strip()
    if not raw_origin:
        raise ValueError("Widget origin cannot be empty")

    parsed = urlsplit(raw_origin)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Widget origins must start with http:// or https://")

    if parsed.username or parsed.password:
        raise ValueError("Widget origins cannot include credentials")

    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


# ========== Схемы chat и context ==========


class PrechatSubmission(BaseModel):
    """Идентичность посетителя до первого хода (#41).

    **Не в prompt.** Пишутся на сессию и lead; chat не добавляет их в `messages`.
    Email здесь не валидируется: опечатка в prechat не блокирует вопрос;
    виджет валидирует по ходу, `/leads` — строго.
    """

    name: Optional[str] = Field(None, max_length=LEAD_NAME_MAX_LENGTH)
    email: Optional[str] = Field(None, max_length=255)

class ChatRequest(BaseModel):
    """Запрос чата"""

    agent_id: str = Field(..., description="Agent ID")
    message: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="Сообщение пользователя (лимит 1000 символов — защита от OOM)",
    )

    @field_validator("message")
    @classmethod
    def reject_null_byte(cls, value: str) -> str:
        # PostgreSQL text отвергает U+0000. SQLite сохранял — такое сообщение
        # нужно отклонить до драйвера.
        if "\x00" in value:
            raise ValueError("message must not contain a null byte")
        return value

    locale: Optional[str] = Field(None, description="Язык")
    session_id: Optional[str] = Field(
        None, max_length=200, description="ID сессии (многоходовый диалог)"
    )
    # #46: подписанная identity — `<email>:<64 hex>` (до 319 символов), лимит
    # должен вмещать и адрес, и старый анонимный random id.
    visitor_id: Optional[str] = Field(
        None, max_length=320, description="Идентификатор посетителя"
    )
    # Геоданные с клиента (если нельзя вывести из IP)
    timezone: Optional[str] = Field(None, description="Часовой пояс клиента")
    params: Optional[Dict[str, Any]] = Field(
        None, description="Параметры инференса (temperature, max_tokens и т.д.)"
    )
    # #66: preview-ход — оператор в Playground. Флаг — *запрос*, не разрешение:
    # chat path принимает его только с валидным admin bearer, публичный endpoint — нет.
    # Одна задача: agent без ключа отдаёт keyword path независимо от `fallback_mode`.
    # По умолчанию False — все существующие вызовы без изменений.
    preview: bool = Field(
        False,
        description="Admin-only Playground turn (#66): keyless agents serve the keyword path",
    )
    # #40: контекст host-page из `window.Basjoo.setContext({before, after})`.
    # Недоверенный текст: лимит и обёртка в помеченный блок на сервере, не инструкции.
    context_before: Optional[str] = Field(
        None,
        max_length=4000,
        description="Host-page context inserted before the instruction block (#40)",
    )
    context_after: Optional[str] = Field(
        None,
        max_length=4000,
        description="Host-page context inserted after the retrieval results (#40)",
    )
    # #41: ответы prechat-формы. На сессии (и как lead), не в prompt — см. `test_prechat_isolation.py`.
    prechat: Optional[PrechatSubmission] = Field(
        None, description="Visitor identity captured by the prechat form (#41)"
    )
    # #71: id из `POST /api/v1/chat/attachments`, не больше `ATTACHMENT_MAX_FILES`.
    # Пусто/нет = обычный текстовый ход (как у всех старых клиентов). Chat path
    # грузит строки, parsed text — недоверенный материал, не наоборот.
    attachment_ids: Optional[List[str]] = Field(
        None,
        max_length=ATTACHMENT_MAX_FILES,
        description="Attachment ids from POST /chat/attachments (max 5, #71)",
    )

class ChatAttachmentPayload(BaseModel):
    """Одно вложение, как отдаёт `POST /chat/attachments` (#71).

    Без `text_content`: распарсенный текст — материал prompt, не client payload.
    """

    id: str
    session_id: Optional[str] = None
    message_id: Optional[int] = None
    kind: str = "document"
    filename: str
    mime: Optional[str] = None
    size_bytes: int = 0
    status: str = "uploaded"
    created_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class SourceItem(BaseModel):
    """Элемент источника"""

    type: Literal["url", "file"] = Field(..., description="Тип источника")
    title: Optional[str] = Field(None, description="Заголовок")
    url: Optional[str] = Field(None, description="URL (для типа url)")
    snippet: Optional[str] = Field(None, description="Фрагмент сниппета")
    filename: Optional[str] = Field(None, description="Имя файла (для типа file)")


class UsageInfo(BaseModel):
    """Информация об использовании токенов"""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class ChatResponse(BaseModel):
    """Ответ чата"""

    reply: str = Field(..., description="Ответ AI")
    sources: List[SourceItem] = Field(default_factory=list, description="Источники")
    usage: Optional[UsageInfo] = Field(None, description="Использование токенов")
    session_id: Optional[str] = Field(None, description="ID сессии")
    message_id: Optional[int] = Field(None, description="ID сообщения")
    taken_over: bool = Field(False, description="Сессия перехвачена оператором")
    # #43: кто должен отвечать. Один `mode="human"` (ответ оператора) — НЕ takeover,
    # `taken_over` остаётся False.
    # #60: `scripted` — FAQ по keyword без модели.
    # 3a: `rate_limited` — ход ОТКЛОНЁН лимитом agent в минуту; `reply` — текст лимита,
    # не ответ модели. Клиент отличает отказ от ответа; маркер же на SSE `done`.
    mode: str = Field("ai", description="ai | human | scripted | rate_limited")
    # #43: машинный токен, почему бот молчал
    # (taken_over | resolved | closed | paused | human | after_hours). Null, если ответил.
    # `after_hours` — расписание закрыто, сессия иначе отвечаема — `mode` остаётся `ai`.
    no_answer_reason: Optional[str] = Field(
        None, description="Why the bot did not answer (contract C3)"
    )
    # #60: что дало `mode="scripted"` — сейчас всегда `keyword`. Null для остальных
    # mode — клиент рисует приглушённую пометку из одного поля, без вывода из `mode`.
    matched_by: Optional[str] = Field(
        None, description="What matched a scripted reply (keyword)"
    )


class ContextRequest(BaseModel):
    """Запрос retrieval-контекста"""

    agent_id: str = Field(..., description="Agent ID")
    query: str = Field(..., min_length=1, max_length=500, description="Текст запроса")
    top_k: Optional[int] = Field(5, ge=1, le=20, description="Число результатов")
    locale: Optional[str] = Field(None, description="Код языка")


class ContextItem(BaseModel):
    """Элемент контекста"""

    type: Literal["url", "file"] = Field(..., description="Тип")
    url: Optional[str] = Field(None, description="URL (для типа url)")
    title: Optional[str] = Field(None, description="Заголовок")
    filename: Optional[str] = Field(None, description="Имя файла (для типа file)")
    score: float = Field(..., ge=0, le=1, description="Оценка схожести")


class ContextResponse(BaseModel):
    """Ответ retrieval-контекста"""

    contexts: List[ContextItem] = Field(default_factory=list, description="Результаты retrieval")


# ========== Схемы управления URL ==========


def _validate_safe_ingest_url(url: str) -> str:
    normalized = (url or "").strip()
    if len(normalized) > 2048:
        raise ValueError("URL exceeds maximum length")
    safe, reason = validate_url_safe(normalized)
    if not safe:
        raise ValueError(f"Invalid URL: {normalized}")
    return normalized


class URLCreateRequest(BaseModel):
    """Создание URL-источников знаний"""

    urls: List[str] = Field(..., min_length=1, max_length=10, description="Список URL")

    @field_validator("urls")
    @classmethod
    def validate_urls(cls, urls: List[str]) -> List[str]:
        return [_validate_safe_ingest_url(url) for url in urls]


class URLItem(BaseModel):
    """Элемент URL"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    url: str
    normalized_url: str
    status: Literal["pending", "fetching", "success", "failed"]
    title: Optional[str] = None
    last_fetch_at: Optional[datetime] = None
    is_indexed: bool = False
    created_at: datetime
    updated_at: Optional[datetime] = None
    # Диагностика индексации KB
    indexing_status: Optional[Literal["pending", "processing", "ready", "error"]] = None
    indexing_error: Optional[str] = None
    last_error: Optional[str] = None


class URLListResponse(BaseModel):
    """Ответ со списком URL"""

    urls: List[URLItem]
    total: int
    quota: Dict[str, int] = Field(..., description="Квота (used, max)")
    job_id: Optional[str] = Field(None, description="ID фоновой задачи fetch (автозапуск при новых URL)")
    auto_fetch_queued: bool = Field(False, description="Фоновый fetch уже поставлен в очередь")


class URLRefetchRequest(BaseModel):
    """Запрос повторного fetch URL"""

    url_ids: Optional[List[int]] = Field(
        None, max_length=500, description="ID URL для re-fetch (пусто = все)"
    )
    force: bool = Field(False, description="Принудительный re-fetch (игнорировать content hash)")


class URLRefetchResponse(BaseModel):
    """Ответ на повторный fetch"""

    job_id: str
    status: str
    message: str


class SiteCrawlRequest(BaseModel):
    """Запрос crawl сайта"""

    url: str = Field(..., max_length=2048, description="Стартовый URL")
    max_depth: int = Field(2, ge=1, le=5, description="Макс. глубина crawl")
    max_pages: int = Field(20, ge=1, le=500, description="Макс. число страниц")

    @field_validator("url")
    @classmethod
    def validate_url(cls, url: str) -> str:
        return _validate_safe_ingest_url(url)


class SiteCrawlResponse(BaseModel):
    """Ответ crawl сайта"""

    job_id: str = Field(..., description="ID задачи")
    status: str = Field(..., description="Статус задачи")
    discovered: int = Field(..., description="Найдено страниц")
    created: int = Field(..., description="Добавлено URL")
    message: str = Field(..., description="Сообщение о статусе")


# ========== Схемы загрузки файлов ==========


class FileItem(BaseModel):
    """Элемент файла"""

    model_config = ConfigDict(from_attributes=True)

    id: str
    filename: str
    file_size: Optional[int] = None
    file_type: Optional[str] = Field(None, description="MIME type of the file (e.g., 'text/plain', 'application/pdf')")
    status: Literal["uploading", "processing", "ready", "failed", "pending"] = (
        "uploading"
    )
    # Локализованное безопасное предложение для клиента (legacy readers).
    error_message: Optional[str] = None
    # #47: сохранённая upstream-причина, дословно
    # (`401 Unauthorized from https://api.openai.com/v1/embeddings`). Null, если
    # процессор не записал причину — UI падает на `error_message`. Намеренно без
    # перевода: это слова провайдера.
    error_detail: Optional[str] = None
    # #47 двухфазная загрузка: фаза ingest строки
    # (`uploaded` | `parsing` | `chunking` | `embedding` | `indexing` | `done`).
    processing_stage: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime] = None


class FileListResponse(BaseModel):
    """Ответ со списком файлов"""

    files: List[FileItem]
    total: int
    quota: Dict[str, int] = Field(..., description="Квота (used, max)")


class FileUploadResponse(BaseModel):
    """Ответ загрузки файлов"""

    uploaded: int = Field(..., description="Успешно загружено")
    failed: int = Field(..., description="Ошибок")
    files: List[FileItem] = Field(default_factory=list, description="Список загруженных файлов")
    errors: List[str] = Field(default_factory=list, description="Ошибки")


# ========== Схемы knowledge base ==========

# `local` — self-hosted TEI (без API key, фиксированный in-network base URL).
EMBEDDING_PROVIDERS = ("jina", "siliconflow", "custom", "local")

class KbAgentRef(BaseModel):
    """Ссылка на agent в детальном payload KB"""

    id: str
    name: str

class KbDetail(BaseModel):
    """Детали KB (конфиг, счётчики, привязанный agent)"""

    id: str
    name: str
    workspace_id: Optional[int] = None
    embedding_provider: str
    embedding_model: str
    embedding_base_url: Optional[str] = None
    embedding_batch_size: int = 4
    embedding_dimension: Optional[int] = None
    chunk_size: int = 512
    chunk_overlap: int = 64
    status: str = "active"
    is_locked: bool = False
    error_message: Optional[str] = None
    document_count: int = 0
    ready_document_count: int = 0
    total_chunks: int = 0
    bound_agent: Optional[KbAgentRef] = None

class KbListResponse(BaseModel):
    """Ответ со списком knowledge base"""

    knowledge_bases: List[KbDetail] = Field(default_factory=list)
    total: int = 0

class _KbChunkShape(BaseModel):
    """Поля размера чанка в create и update payload"""

    chunk_size: int = Field(512, ge=128, le=2048)
    chunk_overlap: int = Field(64, ge=0, le=512)

    @field_validator("chunk_overlap")
    @classmethod
    def validate_chunk_overlap(cls, value: int, info) -> int:
        chunk_size = info.data.get("chunk_size")
        if chunk_size is not None and value >= chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        return value

class KbCreateRequest(_KbChunkShape):
    """Создать KB (probe провайдера валидирует ключ)"""

    name: str = Field(..., min_length=1, max_length=100)
    embedding_provider: Literal["jina", "siliconflow", "custom", "local"] = "jina"
    embedding_model: str = Field(..., min_length=1, max_length=100)
    embedding_base_url: Optional[str] = Field(None, max_length=500)
    # По умолчанию пусто: `local` без ключа (endpoint требует ключ у остальных).
    
    embedding_api_key: str = Field("", max_length=500)
    embedding_batch_size: int = Field(4, ge=1, le=64)

class KbUpdateRequest(BaseModel):
    """Обновить конфиг KB. Поля embedding → 409, если есть контент."""

    name: Optional[str] = Field(None, min_length=1, max_length=100)
    chunk_size: Optional[int] = Field(None, ge=128, le=2048)
    chunk_overlap: Optional[int] = Field(None, ge=0, le=512)
    embedding_provider: Optional[Literal["jina", "siliconflow", "custom", "local"]] = None
    embedding_model: Optional[str] = Field(None, min_length=1, max_length=100)
    embedding_base_url: Optional[str] = Field(None, max_length=500)
    embedding_api_key: Optional[str] = Field(None, min_length=1)

class KbResetRequest(BaseModel):
    """Сброс KB: новый embedding-конфиг и реиндекс всех документов"""

    embedding_provider: Literal["jina", "siliconflow", "custom", "local"] = "jina"
    embedding_model: str = Field(..., min_length=1, max_length=100)
    embedding_base_url: Optional[str] = Field(None, max_length=500)
    embedding_api_key: Optional[str] = Field(None, min_length=1)
    embedding_batch_size: Optional[int] = Field(None, ge=1, le=64)

class KbEmbeddingTestRequest(BaseModel):
    """Проверить embedding-провайдера без сохранения"""

    embedding_provider: Literal["jina", "siliconflow", "custom", "local"] = "jina"
    embedding_model: str = Field(..., min_length=1, max_length=100)
    embedding_base_url: Optional[str] = Field(None, max_length=500)
    # Как в create: без ключа probe только для `local`.
    embedding_api_key: str = Field("", max_length=500)

class KbEmbeddingTestResponse(BaseModel):
    """Результат probe embedding-провайдера"""

    success: bool
    dimension: Optional[int] = None
    message: str

class KbResetResponse(BaseModel):
    """Результат сброса: документы в очереди на реиндекс"""

    status: str
    kb_id: str
    requeued_documents: int = 0
    doc_ids: List[str] = Field(default_factory=list)

class KbDeleteResponse(BaseModel):
    """Ответ удаления KB"""

    deleted: bool = True

class KbBindRequest(BaseModel):
    """Привязать/отвязать KB к agent (`kb_id=null` — отвязка)"""

    kb_id: Optional[str] = None

class KbBindResponse(BaseModel):
    """Результат привязки: обновлённый agent и детали KB"""

    agent: "AgentConfig"
    knowledge_base: Optional[KbDetail] = None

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
        default=DEFAULT_RATE_LIMIT_REPLY,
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


class AgentUpdateRequest(BaseModel):
    """Обновление конфигурации Agent"""

    name: Optional[str] = Field(None, min_length=1, max_length=12)

    @field_validator("name", mode="before")
    @classmethod
    def validate_name(cls, value: Any) -> Any:
        return _validate_agent_name(value)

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
        return _validate_safe_ingest_url(candidate)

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


AGENT_NAME_MAX_DISPLAY_WIDTH = 12


def _agent_name_display_width(value: str) -> int:
    import unicodedata

    return sum(
        2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in value
    )


def _validate_agent_name(value: Any) -> Any:
    if value is None or not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        raise ValueError("Agent name cannot be empty")
    width = _agent_name_display_width(stripped)
    if width > AGENT_NAME_MAX_DISPLAY_WIDTH:
        raise ValueError(
            f"Agent name must be at most {AGENT_NAME_MAX_DISPLAY_WIDTH} display units "
            "(12 ASCII characters or 6 Chinese characters)"
        )
    return stripped


class AgentCreateRequest(BaseModel):
    """Создание Agent"""

    name: str = Field(..., min_length=1, max_length=12)
    description: str | None = Field(None, max_length=200)

    @field_validator("name", mode="before")
    @classmethod
    def validate_name(cls, value: Any) -> Any:
        return _validate_agent_name(value)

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


class AgentMemberItem(BaseModel):
    id: int
    email: str
    name: str
    is_active: bool
    role: str
    member_role: str


class AgentMemberListResponse(BaseModel):
    members: list[AgentMemberItem]
    total: int


# ========== Схемы управления индексом ==========


class IndexRebuildRequest(BaseModel):
    """Запрос rebuild индекса"""

    force: bool = Field(False, description="Принудительный rebuild")


class IndexRebuildResponse(BaseModel):
    """Ответ rebuild индекса"""

    job_id: str
    status: str
    message: str


class URLCancelResponse(BaseModel):
    """Ответ отмены URL-задачи"""

    cancelled: int
    task_ids: List[str]
    message: str

# ========== Схемы источников в scope KB ==========

class KbIndexStatusResponse(BaseModel):
    """Статус index-задачи для одной KB."""

    kb_id: str
    job_id: Optional[str] = None
    status: str
    result: Optional[Dict[str, Any]] = None


# ========== Схемы квот ==========


class QuotaInfo(BaseModel):
    """Информация о квоте"""

    max_agents: int
    max_urls: int
    max_files: int
    max_total_text_mb: int
    used_agents: int
    used_urls: int
    used_files: int
    used_total_text_mb: float
    remaining_urls: int
    remaining_files: int


# ========== Схемы сессий ==========


class SessionListItem(BaseModel):
    """Элемент списка сессий"""

    id: str
    session_id: str
    visitor_id: str | None = None
    visitor_country: str | None = None
    visitor_city: str | None = None
    status: str = "active"
    # #43: кто должен отвечать. `taken_over` ⇒ mode == "human", но один ответ
    # оператора (`mode == "human"`) не трогает `status`.
    mode: str = "ai"
    # #41/#72: identity из prechat, чтобы шапка транскрипта в консоли назвала
    # посетителя без второго запроса. NULL, если форму пропустили.
    contact_name: str | None = None
    contact_email: str | None = None
    human_replied_at: datetime | None = None
    message_count: int = 0
    created_at: datetime
    updated_at: datetime | None = None
    last_message: str | None = None


class SessionListResponse(BaseModel):
    """Ответ списка сессий"""

    items: list[SessionListItem]
    total: int


# ========== Схемы auth ==========


class AdminRegisterRequest(BaseModel):
    """Регистрация администратора"""

    email: str = Field(..., min_length=1, max_length=255)
    password: str = Field(..., min_length=8, max_length=100)
    name: str = Field(..., min_length=1, max_length=100)


class AdminLoginRequest(BaseModel):
    """Вход администратора"""

    email: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


class AdminResponse(BaseModel):
    """Информация об администраторе"""

    id: int
    email: str
    name: str
    is_active: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TokenResponse(BaseModel):
    """Ответ с токеном"""

    access_token: str
    token_type: str = "bearer"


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


# ========== Схемы сводки источников ==========


class SourcesURLSummary(BaseModel):
    """Статистика URL-источников"""

    total: int = Field(..., description="Всего URL")
    indexed: int = Field(..., description="Проиндексировано")
    pending: int = Field(..., description="Ожидают индексации")
    total_size_kb: float = Field(..., description="Общий размер (КБ)")


class SourcesFileSummary(BaseModel):
    """Статистика файловых источников"""

    total: int = Field(..., description="Всего файлов")
    ready: int = Field(..., description="Готово")
    processing: int = Field(..., description="В обработке")
    total_size_kb: float = Field(..., description="Общий размер (КБ)")


class SourcesSummaryResponse(BaseModel):
    """Ответ статистики источников знаний"""

    urls: SourcesURLSummary
    files: SourcesFileSummary
    has_pending: bool = Field(..., description="Есть ли незавершённый контент")

# AgentConfig после KB-схем (KbBindResponse встраивает его).
KbBindResponse.model_rebuild()

# ========== Curated Q&A и procedures (#39) ==========

class QaItemPayload(BaseModel):
    """Одна curated Q&A пара, как отдаёт admin API."""

    id: str
    kb_id: str
    question: str
    answer: str
    enabled: bool
    hits: int
    last_hit_at: Optional[datetime] = None
    source: str
    source_message_id: Optional[int] = None
    # #60 — нормализованные триггеры для LLM-free fallback. Пусто = keyword path
    # никогда не отдаёт; semantic path всё ещё видит пару.
    keywords: List[str] = Field(default_factory=list)
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @field_validator("keywords", mode="before")
    @classmethod
    def _keywords_never_null(cls, value: Optional[List[str]]) -> List[str]:
        """Колонка nullable (pre-#60 = `NULL`), API — нет.

        `[]` — единственное написание «у пары нет триггеров», чтобы admin UI
        не различал null и empty.
        """
        return list(value or [])

    model_config = ConfigDict(from_attributes=True)

class QaItemListResponse(BaseModel):
    """`GET /knowledge-bases/{kb_id}/qa-items`."""

    items: List[QaItemPayload] = Field(default_factory=list)
    total: int = 0

class QaItemCreateRequest(BaseModel):
    """Создать пару. `question`/`answer` обязательны и не пустые."""

    question: str = Field(..., min_length=1)
    answer: str = Field(..., min_length=1)
    # #60 — нормализация и валидация на endpoint; один `keyword_fallback.normalize`, как у matcher.
    keywords: List[str] = Field(default_factory=list)

    @field_validator("question", "answer")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        text = (value or "").strip()
        if not text:
            raise ValueError("must not be blank")
        return text

class QaItemUpdateRequest(BaseModel):
    """Частичное обновление; пишутся только переданные поля."""

    question: Optional[str] = Field(None, min_length=1)
    answer: Optional[str] = Field(None, min_length=1)
    enabled: Optional[bool] = None
    # #60 — нет поля = keywords не трогаем, `[]` = очистить.
    keywords: Optional[List[str]] = None

    @field_validator("question", "answer")
    @classmethod
    def _not_blank(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        text = value.strip()
        if not text:
            raise ValueError("must not be blank")
        return text

class QaMatchRequest(BaseModel):
    """`POST .../qa-items:match` — тестер оператора."""

    message: str = Field(..., min_length=1)

class QaMatchResponse(BaseModel):
    """Что отдаст LLM-free keyword path на одно сообщение.

    При промахе `matched` — `None`, `score`/`matched_keywords` пусты:
    промах — обычный ответ, не ошибка.
    """

    matched: Optional[QaItemPayload] = None
    score: Optional[float] = None
    matched_keywords: List[str] = Field(default_factory=list)

class QaImportPair(BaseModel):
    """Одна строка bulk import (CSV/вставка)."""

    question: str = ""
    answer: str = ""

class QaImportRequest(BaseModel):
    """`POST /knowledge-bases/{kb_id}/qa-items:import`."""

    items: List[QaImportPair] = Field(default_factory=list)

class QaImportResponse(BaseModel):
    """Результат import: дубликаты и пустые строки пропускаются, не fatal."""

    created: int = 0
    skipped: int = 0

class ReviseAnswerRequest(BaseModel):
    """Коррекция оператора на последний ход сессии."""

    answer: str = Field(..., min_length=1)

    @field_validator("answer")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        text = (value or "").strip()
        if not text:
            raise ValueError("must not be blank")
        return text

class ReviseAnswerResponse(BaseModel):
    """`POST /admin/sessions/{session_id}/revise-answer`."""

    qa_item: QaItemPayload
    replaced: bool = False

class QaFromMessageResponse(BaseModel):
    """`POST /admin/qa/from-message/{message_id}` (#42 reuses it)."""

    qa_item: QaItemPayload

class UnansweredItem(BaseModel):
    """Строка очереди триажа #42.

    `question` — сообщение посетителя (не ответ и не текст ассистента), чтобы
    оператор видел, что реально спросили.
    """

    message_id: int
    session_id: str
    question: str
    answer: str
    confidence: Optional[float] = None
    created_at: Optional[datetime] = None
    occurrences: int = 1

class UnansweredListResponse(BaseModel):
    """`GET /admin/sessions/unanswered`."""

    items: List[UnansweredItem] = Field(default_factory=list)
    total: int = 0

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


# ========== #41: лиды, email транскрипта, feedback ==========


class LeadSubmitRequest(BaseModel):
    """`POST /api/v1/leads` — offline-форма виджета.

    Правила полей — acceptance-контракт: плохой submit = **field-level** 422
    (`loc == ["body", "<field>"]`), чтобы виджет подсветил поле, а не toast.
    """

    agent_id: str = Field(..., min_length=1, max_length=50)
    session_id: Optional[str] = Field(None, max_length=200)
    name: str = Field(..., min_length=1, max_length=LEAD_NAME_MAX_LENGTH)
    email: str = Field(...)
    message: Optional[str] = Field(None, max_length=LEAD_MESSAGE_MAX_LENGTH)
    page_url: Optional[str] = Field(None, max_length=1000)
    # offline-form (default) | prechat | trigger. `manual` — только оператор.
    source: Literal["offline-form", "prechat", "trigger"] = "offline-form"

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        # max_length задаёт Field; здесь только отсекаем "   " (проходит min_length,
        # но не имя). Пустое имя — field-level 422.
        stripped = (value or "").strip()
        if not stripped:
            raise ValueError("Name cannot be blank")
        return stripped

    @field_validator("message")
    @classmethod
    def _validate_message(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        # `email-validator` не зависимость и не должен появиться на публичном path —
        # проверка stdlib: один `@`, домен с точкой, без пробелов и display-name.
        # Провал — 422 с `loc` на это поле; виджет мапит на свой input.
        cleaned = (value or "").strip()
        if not is_plausible_email(cleaned):
            raise ValueError("Enter a valid email address")
        return cleaned


class LeadPayload(BaseModel):
    """Один лид, как рисует дашборд."""

    id: str
    agent_id: str
    session_id: Optional[str] = None
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    message: Optional[str] = None
    source: str = "offline-form"
    page_url: Optional[str] = None
    contacted: bool = False
    contacted_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class LeadListResponse(BaseModel):
    """`GET /api/v1/admin/leads`."""

    items: List[LeadPayload] = Field(default_factory=list)
    total: int = 0
    uncontacted: int = 0


class LeadContactedRequest(BaseModel):
    """Переключатель «связались» в дашборде."""

    contacted: bool


class TranscriptEmailResponse(BaseModel):
    """`POST /api/v1/admin/sessions/{id}/email-transcript`.

    При повторном вызове для той же сессии `sent` — false: условный UPDATE
    делает двойной клик / повтор scheduler no-op с тем же стабильным телом 200.
    """

    success: bool
    sent: bool
    already_sent: bool = False
    recipient: Optional[str] = None
    sent_at: Optional[datetime] = None
    message: Optional[str] = None


class MessageFeedbackRequest(BaseModel):
    """Оценка хода ассистента: 1 вверх, -1 вниз, 0 сброс."""

    value: int = Field(..., description="1 up, -1 down, 0 clear")


class MessageFeedbackPayload(BaseModel):
    """Голос как хранится: `rating` на строке сообщения *посетителя*.

    `rating` — `-1 / 0 / +1` на user-ходе, на который отвечал `assistant_message_id`
    (колонка spine `chat_messages.rating`) — голос в контексте транскрипта.
    """

    message_id: int
    assistant_message_id: int
    session_id: str
    rating: int
    cleared: bool = False

# ========== #74: макросы ответов оператора ==========

class MacroPayload(BaseModel):
    """Сохранённый ответ, как `/api/v1/admin/macros`.

    В scope workspace: macro чужого workspace — тот же 404, что и отсутствующий;
    `workspace_id` эхом для assert консоли, не для маршрутизации.
    """

    id: str
    workspace_id: Optional[int] = None
    name: str
    body: str
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

class MacroCreateRequest(BaseModel):
    """Создать macro; два лимита — контракт API (422 сверх)."""

    name: str = Field(..., min_length=1, max_length=MACRO_NAME_MAX_LENGTH)
    body: str = Field(..., min_length=1, max_length=MACRO_BODY_MAX_LENGTH)

    @field_validator("name", "body")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        text = (value or "").strip()
        if not text:
            raise ValueError("must not be blank")
        return text

class MacroUpdateRequest(BaseModel):
    """Частичное обновление macro; только переданные поля."""

    name: Optional[str] = Field(
        None, min_length=1, max_length=MACRO_NAME_MAX_LENGTH
    )
    body: Optional[str] = Field(
        None, min_length=1, max_length=MACRO_BODY_MAX_LENGTH
    )

    @field_validator("name", "body")
    @classmethod
    def _not_blank(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        text = value.strip()
        if not text:
            raise ValueError("must not be blank")
        return text

class MacroListResponse(BaseModel):
    """`GET /api/v1/admin/macros` — форма для picker консоли."""

    items: List[MacroPayload] = Field(default_factory=list)
    total: int = 0

# ========== #75: закрытие сессии посетителем ==========

class SessionEndResponse(BaseModel):
    """`POST /api/v1/chat/session:end` — квитанция закрытия сессии виджетом.

    `closed_by` эхом: виджет отличает своё закрытие (`visitor`) от idle sweep.
    """

    success: bool = True
    session_id: str
    status: str = "closed"
    closed_by: Optional[str] = "visitor"
