import logging

from app.core.logging import safe_error_message
import secrets
import stat
import uuid
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote_plus

from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

INSECURE_SECRET_VALUES = {
    "",
    "change-me-in-production",
    "your-secret-key-change-in-production",
    "dev-secret-key",
}

DEFAULT_AGENT_ID_FILE = "/app/data/.agent_id"
DEFAULT_AGENT_MAX_TOKENS = 1024
DEFAULT_AGENT_SIMILARITY_THRESHOLD = 0.01  # hybrid search KB; по умолчанию 10% (0.01)


def _is_missing_or_insecure_secret(value: str | None) -> bool:
    normalized = (value or "").strip()
    return not normalized or normalized in INSECURE_SECRET_VALUES


def _load_secret_key_from_file(secret_key_file: str) -> str | None:
    try:
        path = Path(secret_key_file)
        if not path.exists():
            return None

        secret_key = path.read_text(encoding="utf-8").strip()
        return secret_key or None
    except Exception as exc:
        logger.warning("Не удалось загрузить secret key из %s: %s", secret_key_file, safe_error_message(exc))
        return None


def _generate_and_save_secret_key(secret_key_file: str) -> str:
    secret_key = secrets.token_urlsafe(32)
    path = Path(secret_key_file)

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secret_key, encoding="utf-8")
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        logger.info("Создан файл SECRET_KEY: %s", secret_key_file)
    except Exception as exc:
        logger.warning(
            "Не удалось сохранить SECRET_KEY в %s: %s. Используется in-memory fallback.",
            secret_key_file,
            safe_error_message(exc),
        )

    return secret_key


def _is_valid_agent_id(value: str | None) -> bool:
    normalized = (value or "").strip()
    if not normalized.startswith("agt_"):
        return False
    suffix = normalized[4:]
    return len(suffix) == 12 and all(char in "0123456789abcdef" for char in suffix)


def _load_agent_id_from_file(agent_id_file: str) -> str | None:
    try:
        path = Path(agent_id_file)
        if not path.exists():
            return None

        agent_id = path.read_text(encoding="utf-8").strip()
        return agent_id if _is_valid_agent_id(agent_id) else None
    except Exception as exc:
        logger.warning("Не удалось загрузить agent id из %s: %s", agent_id_file, safe_error_message(exc))
        return None


def _save_agent_id(agent_id_file: str, agent_id: str) -> None:
    path = Path(agent_id_file)

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(agent_id, encoding="utf-8")
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    except Exception as exc:
        logger.warning(
            "Не удалось сохранить agent id в %s: %s.",
            agent_id_file,
            safe_error_message(exc),
        )


def _generate_and_save_agent_id(agent_id_file: str) -> str:
    agent_id = f"agt_{uuid.uuid4().hex[:12]}"
    _save_agent_id(agent_id_file, agent_id)
    logger.info("Создан файл agent id по умолчанию: %s", agent_id_file)
    return agent_id


def resolve_database_url(
    *,
    database_url: str,
    user: str,
    password: str,
    host: str,
    port: int,
    database: str,
) -> str:
    """Сначала DATABASE_URL; иначе собираем из POSTGRES_* с URL-кодированием пароля (зарезервированные символы)."""
    explicit = (database_url or "").strip()
    if explicit:
        if explicit.startswith("sqlite"):
            raise ValueError(
                "SQLite is not supported. Set DATABASE_URL=postgresql+asyncpg://user:password@host:5432/database"
            )
        return explicit
    if not (user and password and database):
        return ""
    return (
        f"postgresql+asyncpg://{quote_plus(user)}:{quote_plus(password)}"
        f"@{host or '127.0.0.1'}:{port}/{quote_plus(database)}"
    )


def _dotenv_paths() -> tuple[str, ...]:
    """Загрузить `.env` из cwd, `backend/` и корня репозитория (что есть).

    Alembic и Makefile запускаются с cwd=`backend/`, а `.env` обычно в корне репо —
    голый ``env_file=".env"`` его не находит.
    """
    here = Path(__file__).resolve()
    candidates = (
        Path.cwd() / ".env",
        here.parents[2] / ".env",  # backend/.env
        here.parents[3] / ".env",  # repo root /.env
    )
    seen: set[str] = set()
    paths: list[str] = []
    for path in candidates:
        try:
            resolved = str(path.resolve())
        except OSError:
            continue
        if resolved in seen or not path.is_file():
            continue
        seen.add(resolved)
        paths.append(resolved)
    return tuple(paths)


class Settings(BaseSettings):
    """Конфигурация приложения"""

    model_config = SettingsConfigDict(
        env_file=_dotenv_paths() or None,
        case_sensitive=False,
        extra="allow",
    )

    # DeepSeek API (опционально — можно задать per-agent в консоли)
    deepseek_api_key: str = ""

    # Jina Embedding API
    jina_embedding_api_base: str = "https://api.jina.ai/v1/embeddings"

    # Локальный (self-hosted) embedding — контейнер Text Embeddings Inference
    # с OpenAI-совместимым /v1/embeddings в compose-сети.
    # Провайдер `local` для KB использует эти значения по умолчанию; API key не нужен.
    local_embedding_base_url: str = "http://local-embed:80/v1"
    local_embedding_model: str = "ibm-granite/granite-embedding-97m-multilingual-r2"

    # Микросервис Scrapling
    scrapling_service_url: str = "http://scrapling-service:8001"
    scraping_provider: str = "local_scrapling"
    cloud_scraping_api_url: str = ""
    cloud_scraping_api_key: str = ""
    scraping_timeout_seconds: int = 60
    scraping_agent_concurrency: int = 2
    scraping_workspace_concurrency: int = 6
    scraping_fallback_to_cloud: bool = False

    # PostgreSQL. Приоритет у DATABASE_URL; иначе URL из POSTGRES_*.
    database_url: str = ""
    postgres_user: str = ""
    postgres_password: str = ""
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    postgres_db: str = ""
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_timeout: int = 30

    # Настройки Redis
    redis_url: str = "redis://redis:6379/0"
    redis_cache_ttl: int = 3600  # TTL кэша (секунды)
    redis_rate_limit_ttl: int = 60  # Окно rate limit (секунды)

    # Настройки векторной БД Qdrant
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str | None = None
    qdrant_timeout: float = 30.0

    # JWT-аутентификация
    secret_key: str = ""
    secret_key_file: str = "/app/data/.secret_key"
    default_agent_id: str = ""
    agent_id_file: str = DEFAULT_AGENT_ID_FILE
    create_default_agent_on_bootstrap: bool = False
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 1440

    # Надёжность LLM / embedding
    llm_test_timeout_seconds: int = 10
    llm_retry_attempts: int = 3
    llm_retry_base_delay_seconds: float = 1.0
    llm_retry_max_delay_seconds: float = 8.0
    embedding_cache_max_entries: int = 1000
    embedding_cache_trim_count: int = 200

    # Настройки CORS
    # В проде лучше указать конкретные домены, напр. "https://example.com,https://app.example.com"
    # "*" — все origins; подходит для публичных эндпоинтов без credentials
    allowed_origins: str = "*"
    allowed_methods: str = "GET,POST,PUT,DELETE,OPTIONS"
    allowed_headers: str = "Content-Type,Authorization,X-Requested-With,Accept"

    # Разрешить wildcard CORS для Origin: null (напр. file:// превью виджета).
    # По умолчанию выкл.; явно включать в dev.
    cors_allow_null_origin: bool = False

    # SSRF-защита для ingest URL от пользователя (см. url_safety.py).
    # По умолчанию выкл.: резолвер с fake-ip / ULA (sing-box, clash, split-horizon DNS)
    # иначе отклонит любой реальный fetch как «Resolved to blocked IP». Включать,
    # если деплой доступен недоверенным пользователям и защищает metadata/внутреннюю сеть.
    ssrf_protection_enabled: bool = False

    # CSV hostname'ов, доверенных как LLM base URL (локальный Ollama / vLLM).
    # Без записи localhost и private IP для api_base отклоняются.
    llm_trusted_base_url_hosts: str = ""

    # Адрес, по которому посетители реально ходят (#40). Публичные неаутентифицированные
    # поверхности — `/api/v1/config:public` и `/api/v1/agents/{id}/embed.js` — отдают
    # этот origin, если задан: консоль на `localhost` не вшивает loopback в сниппет.
    # Пусто (по умолчанию): доверять `X-Forwarded-Host`, затем `Host`.
    public_base_url: str = ""

    # Приложение / брендинг (APP_NAME, APP_LOGO_URL, APP_FAVICON_URL)
    app_name: str = "AI Assistant"
    app_logo_url: str = ""
    app_favicon_url: str = ""
    app_port: int = 8000

    # Rate limit API
    default_rate_limit: int = 100
    rate_limit_per_minute: int = 1000
    rate_limit_burst_size: int = 200

    # Rate limit входа
    login_rate_limit_max_attempts: int = 5
    login_rate_limit_window_seconds: int = 300

    # Reverse proxy, которым можно верить forwarded-заголовкам (CSV IP).
    # X-Forwarded-For / X-Real-IP контролирует клиент, пока peer не в списке;
    # пусто (по умолчанию) — не доверять никому, лимитер по адресу сокета.
    # nginx выставляет X-Real-IP и X-Forwarded-For — указать контейнер nginx,
    # чтобы учёт per-visitor шёл там.
    trusted_proxy_ips: str = ""

    # Logging (LOG_LEVEL / LOG_FORMAT)
    log_level: str = "info"
    log_format: str = "text"  # text | json

    # #41 — email транскрипта. Нет host/from = SMTP не настроен → маршрут отвечает 503, не 500.
    # `SMTP_USE_TLS` по умолчанию вкл. (STARTTLS); отправитель падает обратно на `SMTP_USER`.
    smtp_host: str = ""
    smtp_port: str = "587"
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_use_tls: str = "true"

    def model_post_init(self, __context) -> None:
        secret_key_file = self.secret_key_file.strip() or "/app/data/.secret_key"
        object.__setattr__(self, "secret_key_file", secret_key_file)

        agent_id_file = self.agent_id_file.strip() or DEFAULT_AGENT_ID_FILE
        object.__setattr__(self, "agent_id_file", agent_id_file)

        if not self.allowed_origins.strip():
            # По умолчанию без wildcard — ALLOWED_ORIGINS задают явно.
            object.__setattr__(self, "allowed_origins", "")

        if not self.allowed_methods.strip():
            object.__setattr__(self, "allowed_methods", "GET,POST,PUT,DELETE,OPTIONS")

        if not self.allowed_headers.strip():
            object.__setattr__(
                self,
                "allowed_headers",
                "Content-Type,Authorization,X-Requested-With,Accept",
            )

        # Хвостовой слэш — опечатка, не путь: origin — префикс сниппета,
        # `https://x/` даст `//api` в embed.
        object.__setattr__(
            self, "public_base_url", self.public_base_url.strip().rstrip("/")
        )

        if _is_missing_or_insecure_secret(self.secret_key):
            resolved_secret = _load_secret_key_from_file(secret_key_file)
            if not resolved_secret:
                resolved_secret = _generate_and_save_secret_key(secret_key_file)
            object.__setattr__(self, "secret_key", resolved_secret)

        resolved_agent_id = self.default_agent_id.strip()
        if resolved_agent_id and not _is_valid_agent_id(resolved_agent_id):
            logger.warning(
                "Игнорируется некорректный DEFAULT_AGENT_ID %r. Ожидается формат agt_<12 lowercase hex chars>.",
                resolved_agent_id,
            )
            resolved_agent_id = ""

        if resolved_agent_id:
            _save_agent_id(agent_id_file, resolved_agent_id)
        else:
            file_agent_id = _load_agent_id_from_file(agent_id_file)
            if file_agent_id:
                resolved_agent_id = file_agent_id
            else:
                resolved_agent_id = _generate_and_save_agent_id(agent_id_file)

        object.__setattr__(self, "default_agent_id", resolved_agent_id)
        object.__setattr__(
            self,
            "database_url",
            resolve_database_url(
                database_url=self.database_url,
                user=self.postgres_user,
                password=self.postgres_password,
                host=self.postgres_host,
                port=self.postgres_port,
                database=self.postgres_db,
            ),
        )

    @property
    def trusted_proxy_ips_list(self) -> list[str]:
        """Преобразовать CSV доверенных proxy IP в список"""
        return [
            ip.strip()
            for ip in self.trusted_proxy_ips.split(",")
            if ip.strip()
        ]

    @property
    def cors_origins_list(self) -> list[str]:
        """Преобразовать CSV-строку в список"""
        return [
            origin.strip()
            for origin in self.allowed_origins.split(",")
            if origin.strip()
        ]

    @property
    def cors_methods_list(self) -> list[str]:
        """Преобразовать CSV HTTP-методов в список"""
        methods = [
            method.strip()
            for method in self.allowed_methods.split(",")
            if method.strip()
        ]
        return methods or ["GET", "POST", "PUT", "DELETE", "OPTIONS"]

    @property
    def cors_headers_list(self) -> list[str]:
        """Преобразовать CSV заголовков в список"""
        headers = [
            header.strip()
            for header in self.allowed_headers.split(",")
            if header.strip()
        ]
        return headers or [
            "Content-Type",
            "Authorization",
            "X-Requested-With",
            "Accept",
        ]


@lru_cache
def get_settings() -> Settings:
    """Получить singleton конфигурации"""
    return Settings()


settings = get_settings()
