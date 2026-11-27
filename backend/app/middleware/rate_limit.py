"""Middleware rate limit на уровне API.

Два режима:
1. Распределённый лимит через Redis (прод)
2. In-memory лимит (dev/тесты)
"""

from collections import defaultdict, deque
import logging

from app.core.logging import safe_error_message
import time
import uuid
from typing import Deque, Dict, Optional, Tuple

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from app.core.config import settings

logger = logging.getLogger(__name__)

PUBLIC_RATE_LIMIT_PATH_PREFIXES = (
    "/api/v1/chat",
    "/api/v1/contexts",
    "/api/v1/config:public",
)


def _append_vary_header(response: Response, value: str) -> None:
    """Добавить значение в заголовок Vary без дублирования."""
    existing = response.headers.get("Vary")
    if not existing:
        response.headers["Vary"] = value
        return

    values = [item.strip() for item in existing.split(",") if item.strip()]
    if value not in values:
        response.headers["Vary"] = ", ".join([*values, value])


def apply_cors_headers(request: Request, response: Response) -> Response:
    """CORS-заголовки для ранних ответов middleware, минуя CORSMiddleware."""
    origin = request.headers.get("origin")

    # Нет Origin — CORS не нужен (не браузер / server-to-server)
    if origin is None or origin == "":
        return response

    # Origin: null (file://) — только при явном cors_allow_null_origin
    if origin == "null":
        if settings.cors_allow_null_origin:
            response.headers["Access-Control-Allow-Origin"] = "*"
            response.headers["Access-Control-Allow-Methods"] = settings.allowed_methods
            response.headers["Access-Control-Allow-Headers"] = settings.allowed_headers
        return response

    allowed_origins = settings.cors_origins_list
    if "*" in allowed_origins:
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Methods"] = settings.allowed_methods
        response.headers["Access-Control-Allow-Headers"] = settings.allowed_headers
        return response

    if origin in allowed_origins:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Methods"] = settings.allowed_methods
        response.headers["Access-Control-Allow-Headers"] = settings.allowed_headers
        _append_vary_header(response, "Origin")

    return response


def _trusted_networks() -> list:
    """Разобрать `TRUSTED_PROXY_IPS` в сети ipaddress (голый IP → /32 или /128).

    CIDR позволяет доверять всему docker bridge, а не фиксировать IP контейнера после каждого `compose up`.
    """
    import ipaddress

    networks = []
    for entry in settings.trusted_proxy_ips_list:
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            logger.warning("Игнорируется некорректная запись TRUSTED_PROXY_IPS %r", entry)
    return networks


def _is_trusted(ip: str, networks: list) -> bool:
    import ipaddress

    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(address in network for network in networks)


def get_request_client_ip(request: Request) -> str:
    """IP клиента-источника; forwarded-заголовки — только от доверенного proxy.

    `X-Forwarded-For` и `X-Real-IP` задаёт клиент: можно сбросить per-IP счётчик.
    Имеют смысл, если immediate peer — наша инфраструктура из `TRUSTED_PROXY_IPS`;
    иначе ответ — адрес peer. У доверенного peer цепочку читаем справа: только
    последние хопы добавили свои proxy; клиент может prepend что угодно.
    """
    peer = request.client.host if request.client and request.client.host else ""
    trusted = _trusted_networks()

    if not peer or not _is_trusted(peer, trusted):
        return peer or "unknown"

    forwarded = request.headers.get("X-Forwarded-For", "")
    chain = [candidate.strip() for candidate in forwarded.split(",") if candidate.strip()]
    for candidate in reversed(chain):
        if not _is_trusted(candidate, trusted):
            return candidate

    real_ip = request.headers.get("X-Real-IP", "").strip()
    if real_ip and not _is_trusted(real_ip, trusted):
        return real_ip

    return peer


def should_apply_rate_limit(request: Request) -> bool:
    """Rate limit только на публичных client-facing эндпоинтах."""
    if request.method == "OPTIONS":
        return False

    path = request.url.path
    return path.startswith(PUBLIC_RATE_LIMIT_PATH_PREFIXES)


def check_memory_sliding_window(
    history_map: Dict[str, Deque[float]],
    key: str,
    *,
    max_requests: int,
    window_seconds: int,
) -> Tuple[bool, int]:
    """Общий in-memory лимитер со скользящим окном.

    Хранит только метки времени внутри окна и возвращает остаток квоты.
    """
    now = time.time()
    history = history_map.get(key)
    if history is None:
        history = deque()
        history_map[key] = history

    while history and now - history[0] >= window_seconds:
        history.popleft()

    if not history:
        history_map.pop(key, None)
        history = deque()
        history_map[key] = history

    if len(history) >= max_requests:
        return False, 0

    history.append(now)
    remaining = max(0, max_requests - len(history))
    return True, remaining


def count_memory_sliding_window(
    history_map: Dict[str, Deque[float]],
    key: str,
    *,
    window_seconds: int,
) -> int:
    """Считать события в окне БЕЗ записи нового.

    Лимитер, который только append, не отличит «уже перебор» от «эта попытка
    исчерпала квоту» — из-за этого успешный логин съедал brute-force allowance.
    """
    now = time.time()
    history = history_map.get(key)
    if not history:
        return 0

    while history and now - history[0] >= window_seconds:
        history.popleft()

    if not history:
        history_map.pop(key, None)
        return 0

    return len(history)

def record_memory_sliding_window(
    history_map: Dict[str, Deque[float]], key: str
) -> None:
    """Записать одно событие по ключу `key`."""
    history_map.setdefault(key, deque()).append(time.time())

async def count_redis_sliding_window(
    redis_service, key: str, window_seconds: int
) -> int:
    """Число элементов Redis sliding window без добавления нового."""
    now = time.time()
    await redis_service.client.zremrangebyscore(key, 0, now - window_seconds)
    return int(await redis_service.client.zcard(key))

async def record_redis_sliding_window(
    redis_service, key: str, window_seconds: int
) -> None:
    """Добавить элемент в Redis sliding window.

    Уникальный суффикс у member: голый timestamp в `zadd` схлопывает две попытки
    в один float tick в одну score-запись.
    """
    now = time.time()
    await redis_service.client.zadd(key, {f"{now}:{uuid.uuid4().hex}": now})
    await redis_service.client.expire(key, window_seconds)

class RateLimitMiddleware(BaseHTTPMiddleware):
    """Middleware rate limit.

    Поддерживает Redis (распределённо) и in-memory режимы.
    """

    def __init__(
        self,
        app,
        requests_per_minute: int = 60,
        burst_size: int = 10,
        use_redis: bool = True,
    ):
        """Инициализация middleware rate limit.

        Args:
            app: экземпляр FastAPI
            requests_per_minute: макс. запросов в минуту
            burst_size: допустимый burst за короткий интервал
            use_redis: использовать Redis (рекомендуется в проде)
        """
        super().__init__(app)
        self.requests_per_minute = requests_per_minute
        self.burst_size = burst_size
        self.use_redis = use_redis

        # Резервное хранилище для in-memory rate limit
        self.request_history: Dict[str, Deque[float]] = defaultdict(deque)
        self.burst_counters: Dict[str, int] = defaultdict(int)
        self.last_burst_reset: float = time.time()

        # Redis-сервис (ленивая инициализация, изоляция по event loop)
        self._redis_service = None
        self._redis_loop_id: Optional[int] = None

    async def _get_redis(self):
        """Получить Redis-сервис (ленивая инициализация)"""
        if not self.use_redis:
            return None

        try:
            import asyncio
            from app.integrations.redis.service import get_redis

            loop_id = id(asyncio.get_running_loop())
            if self._redis_service is None or self._redis_loop_id != loop_id:
                self._redis_service = await get_redis()
                self._redis_loop_id = loop_id
        except Exception as e:
            logger.warning("Redis недоступен, переход на memory: %s", safe_error_message(e))
            self.use_redis = False
            self._redis_service = None
            self._redis_loop_id = None

        return self._redis_service

    async def dispatch(self, request: Request, call_next):
        """Обработка каждого запроса"""
        if not should_apply_rate_limit(request):
            return await call_next(request)

        client_ip = self._get_client_ip(request)

        # Проверка rate limit
        allowed, remaining = await self._check_rate_limit(client_ip)

        if not allowed:
            logger.warning("Превышен rate limit для IP: %s", client_ip)
            response = JSONResponse(
                status_code=429,
                content={
                    "detail": "请求过于频繁，请稍后再试",
                    "error": "rate_limit_exceeded",
                },
            )
            response.headers["X-RateLimit-Limit"] = str(self.requests_per_minute)
            response.headers["X-RateLimit-Remaining"] = "0"
            return apply_cors_headers(request, response)

        # Обработка запроса
        response = await call_next(request)

        # Заголовки rate limit
        response.headers["X-RateLimit-Limit"] = str(self.requests_per_minute)
        response.headers["X-RateLimit-Remaining"] = str(remaining)

        return response

    def _get_client_ip(self, request: Request) -> str:
        """Получить IP клиента"""
        return get_request_client_ip(request)

    async def _check_rate_limit(self, ip: str) -> Tuple[bool, int]:
        """Проверить, не превышен ли rate limit.

        Args:
            ip: IP клиента

        Returns:
            (разрешено ли, остаток запросов)
        """
        # Пробуем Redis
        redis = await self._get_redis()
        if redis:
            try:
                key = f"rate:ip:{ip}"
                allowed, remaining = await redis.check_rate_limit(
                    key,
                    max_requests=self.requests_per_minute,
                    window_seconds=60,
                )
                return allowed, remaining
            except Exception as e:
                logger.warning("Ошибка Redis rate limit, переход на memory: %s", safe_error_message(e))

        # In-memory rate limit
        return self._check_memory_rate_limit(ip)

    def _check_memory_rate_limit(self, ip: str) -> Tuple[bool, int]:
        """In-memory rate limit (запасной вариант).

        Args:
            ip: IP клиента

        Returns:
            (разрешено ли, остаток запросов)
        """
        current_time = time.time()

        # Проверка burst-лимита
        if current_time - self.last_burst_reset > 1:  # Сброс счётчика burst каждую секунду
            self.burst_counters.clear()
            self.last_burst_reset = current_time

        if self.burst_counters[ip] >= self.burst_size:
            logger.debug("Превышен burst rate limit для IP: %s", ip)
            return False, 0

        allowed, remaining = check_memory_sliding_window(
            self.request_history,
            ip,
            max_requests=self.requests_per_minute,
            window_seconds=60,
        )
        if not allowed:
            logger.debug("Превышен minute rate limit для IP: %s", ip)
            return False, 0

        self.burst_counters[ip] += 1
        return True, remaining
