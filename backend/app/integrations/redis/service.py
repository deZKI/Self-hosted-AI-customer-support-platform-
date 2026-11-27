"""Сервис Redis.

Кэш, rate limit и очередь задач.
"""

import json
import logging

from app.core.logging import safe_error_message
from typing import Any, Optional, Dict

from app.core.config import settings

logger = logging.getLogger(__name__)


class RedisService:
    """Обёртка над Redis"""

    def __init__(self):
        """Инициализация соединения Redis"""
        import redis.asyncio as redis

        self.redis_url = settings.redis_url
        self.cache_ttl = settings.redis_cache_ttl
        self.rate_limit_ttl = settings.redis_rate_limit_ttl

        # Создание пула соединений Redis
        self.pool = redis.ConnectionPool.from_url(
            self.redis_url,
            max_connections=20,
            decode_responses=True,
        )
        self.client = redis.Redis(connection_pool=self.pool)

        logger.info(
            "Сервис Redis инициализирован",
            extra={"event": "redis.service.initialized"},
        )

    async def close(self):
        """Закрыть соединение Redis"""
        await self.client.close()
        await self.pool.disconnect()

    # ========== Кэш ==========

    async def get_cache(self, key: str) -> Optional[Any]:
        """Прочитать из кэша.

        Args:
            key: ключ кэша

        Returns:
            значение или None, если нет
        """
        try:
            value = await self.client.get(key)
            if value:
                return json.loads(value)
            return None
        except Exception as e:
            logger.error("Ошибка Redis get: %s", safe_error_message(e))
            return None

    async def set_cache(
        self,
        key: str,
        value: Any,
        ttl: Optional[int] = None,
    ) -> bool:
        """Записать в кэш.

        Args:
            key: ключ кэша
            value: значение (сериализуется в JSON)
            ttl: TTL в секундах; по умолчанию cache_ttl из конфига

        Returns:
            удалось ли записать
        """
        try:
            ttl = ttl or self.cache_ttl
            await self.client.setex(key, ttl, json.dumps(value, default=str))
            return True
        except Exception as e:
            logger.error("Ошибка Redis set: %s", safe_error_message(e))
            return False

    async def delete_cache(self, key: str) -> bool:
        """Удалить из кэша.

        Args:
            key: ключ кэша

        Returns:
            удалось ли удалить
        """
        try:
            await self.client.delete(key)
            return True
        except Exception as e:
            logger.error("Ошибка Redis delete: %s", safe_error_message(e))
            return False

    async def delete_pattern(self, pattern: str) -> int:
        """Удалить все ключи по шаблону.

        Args:
            pattern: шаблон (напр. "agent:*")

        Returns:
            число удалённых ключей
        """
        try:
            keys = []
            async for key in self.client.scan_iter(match=pattern):
                keys.append(key)
            if keys:
                await self.client.delete(*keys)
            return len(keys)
        except Exception as e:
            logger.error("Ошибка Redis delete pattern: %s", safe_error_message(e))
            return 0

    # ========== Rate limit ==========

    async def check_rate_limit(
        self,
        key: str,
        max_requests: int,
        window_seconds: int = 60,
    ) -> tuple[bool, int]:
        """Проверить rate limit (скользящее окно).

        Args:
            key: ключ лимита (напр. "rate:ip:192.168.1.1")
            max_requests: макс. запросов в окне
            window_seconds: размер окна в секундах

        Returns:
            (разрешено ли, остаток запросов)
        """
        try:
            import time

            now = time.time()
            window_start = now - window_seconds

            # Скользящее окно через Redis sorted set
            pipe = self.client.pipeline()

            # Удаляем записи вне окна
            pipe.zremrangebyscore(key, 0, window_start)

            # Число запросов в текущем окне
            pipe.zcard(key)

            # Добавляем текущий запрос
            pipe.zadd(key, {str(now): now})

            # TTL ключа
            pipe.expire(key, window_seconds)

            results = await pipe.execute()
            current_count = results[1]

            remaining = max(0, max_requests - current_count - 1)
            allowed = current_count < max_requests

            return allowed, remaining

        except Exception as e:
            logger.error("Ошибка Redis rate limit: %s", safe_error_message(e))
            # При ошибке Redis — пропускаем запрос (fail-open)
            return True, max_requests

    async def get_rate_limit_info(
        self,
        key: str,
        window_seconds: int = 60,
    ) -> Dict[str, int]:
        """Информация о rate limit.

        Args:
            key: ключ лимита
            window_seconds: размер окна в секундах

        Returns:
            словарь с данными лимита
        """
        try:
            import time

            now = time.time()
            window_start = now - window_seconds

            # Очистка устаревших и подсчёт
            await self.client.zremrangebyscore(key, 0, window_start)
            count = await self.client.zcard(key)

            return {
                "current_count": count,
                "window_seconds": window_seconds,
            }
        except Exception as e:
            logger.error("Ошибка Redis get rate limit info: %s", safe_error_message(e))
            return {"current_count": 0, "window_seconds": window_seconds}

    # ========== Кэш сессий ==========

    async def cache_agent(self, agent_id: str, agent_data: Dict) -> bool:
        """Закэшировать конфигурацию Agent"""
        key = f"agent:{agent_id}"
        return await self.set_cache(key, agent_data, ttl=300)  # 5 минут

    async def get_cached_agent(self, agent_id: str) -> Optional[Dict]:
        """Получить закэшированную конфигурацию Agent"""
        key = f"agent:{agent_id}"
        return await self.get_cache(key)

    async def invalidate_agent(self, agent_id: str) -> bool:
        """Инвалидировать кэш Agent"""
        key = f"agent:{agent_id}"
        return await self.delete_cache(key)

    async def cache_session(
        self,
        session_id: str,
        session_data: Dict,
        ttl: int = 3600,
    ) -> bool:
        """Закэшировать данные сессии"""
        key = f"session:{session_id}"
        return await self.set_cache(key, session_data, ttl=ttl)

    async def get_cached_session(self, session_id: str) -> Optional[Dict]:
        """Получить закэшированные данные сессии"""
        key = f"session:{session_id}"
        return await self.get_cache(key)

    # ========== Очередь задач ==========

    async def enqueue_task(
        self,
        queue_name: str,
        task_data: Dict,
    ) -> bool:
        """Поставить задачу в очередь.

        Args:
            queue_name: имя очереди
            task_data: данные задачи

        Returns:
            успех
        """
        try:
            await self.client.lpush(
                f"queue:{queue_name}",
                json.dumps(task_data, default=str),
            )
            return True
        except Exception as e:
            logger.error("Ошибка Redis enqueue: %s", safe_error_message(e))
            return False

    async def dequeue_task(
        self,
        queue_name: str,
        timeout: int = 0,
    ) -> Optional[Dict]:
        """Взять задачу из очереди.

        Args:
            queue_name: имя очереди
            timeout: таймаут блокировки (сек); 0 — non-blocking

        Returns:
            данные задачи
        """
        try:
            if timeout > 0:
                result = await self.client.brpop(
                    f"queue:{queue_name}",
                    timeout=timeout,
                )
                if result:
                    return json.loads(result[1])
            else:
                result = await self.client.rpop(f"queue:{queue_name}")
                if result:
                    return json.loads(result)
            return None
        except Exception as e:
            logger.error("Ошибка Redis dequeue: %s", safe_error_message(e))
            return None

    async def get_queue_length(self, queue_name: str) -> int:
        """Длина очереди"""
        try:
            return await self.client.llen(f"queue:{queue_name}")
        except Exception as e:
            logger.error("Ошибка Redis queue length: %s", safe_error_message(e))
            return 0

    # ========== Pub/Sub ==========

    async def publish(self, channel: str, message: dict) -> int:
        """Публикация в канал"""
        try:
            return await self.client.publish(
                channel,
                json.dumps(message, default=str),
            )
        except Exception as e:
            logger.error("Ошибка Redis publish: %s", safe_error_message(e))
            return 0

    def get_pubsub(self):
        """Объект Pub/Sub (для подписки)"""
        return self.client.pubsub()

    # ========== Health check ==========

    async def health_check(self) -> bool:
        """Health check.

        Returns:
            доступен ли Redis
        """
        try:
            await self.client.ping()
            return True
        except Exception as e:
            logger.error("Проверка здоровья Redis не удалась: %s", safe_error_message(e))
            return False


# Глобальный Redis-сервис (изоляция по event loop)
_redis_services: Dict[int, RedisService] = {}


async def get_redis() -> RedisService:
    """Экземпляр Redis-сервиса"""
    import asyncio

    loop_id = id(asyncio.get_running_loop())
    service = _redis_services.get(loop_id)
    if service is None:
        service = RedisService()
        _redis_services[loop_id] = service
    return service


async def close_redis():
    """Закрыть соединение Redis"""
    services = list(_redis_services.values())
    _redis_services.clear()
    for service in services:
        await service.close()
