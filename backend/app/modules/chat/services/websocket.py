"""Менеджер WebSocket-соединений с Redis pub/sub для рассылки между воркерами."""

import asyncio
import json
import logging

from app.core.logging import safe_error_message
from typing import Set

from fastapi import WebSocket

logger = logging.getLogger(__name__)

ADMIN_CHANNEL = "admin_chat_updates"


class ConnectionManager:
    """Активные admin WebSocket-соединения на этом воркере."""

    def __init__(self):
        self._connections: Set[WebSocket] = set()
        self._listener_task: asyncio.Task | None = None

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self._connections.add(websocket)
        logger.info("Admin WebSocket подключён, всего: %s", len(self._connections), extra={"event": "websocket.admin.connected"})

        if self._listener_task is None or self._listener_task.done():
            self._listener_task = asyncio.create_task(self._redis_listener())

    def disconnect(self, websocket: WebSocket):
        self._connections.discard(websocket)
        logger.info("Admin WebSocket отключён, всего: %s", len(self._connections), extra={"event": "websocket.admin.disconnected"})

    async def broadcast_local(self, message: dict):
        """Отправить сообщение всем соединениям на этом воркере."""
        dead: list[WebSocket] = []
        for ws in self._connections:
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._connections.discard(ws)

    async def publish(self, message: dict):
        """Опубликовать сообщение через Redis, чтобы его получили все воркеры."""
        try:
            from app.integrations.redis.service import get_redis

            redis = await get_redis()
            await redis.publish(ADMIN_CHANNEL, message)
        except Exception as e:
            logger.error("Публикация WebSocket не удалась: %s", safe_error_message(e))
            await self.broadcast_local(message)

    async def _redis_listener(self):
        """Фоновая задача: подписка на Redis и пересылка локальным соединениям."""
        try:
            from app.integrations.redis.service import get_redis

            redis = await get_redis()
            pubsub = redis.get_pubsub()
            await pubsub.subscribe(ADMIN_CHANNEL)
            logger.info("Redis pub/sub listener запущен для admin WebSocket")

            while self._connections:
                try:
                    msg = await pubsub.get_message(
                        ignore_subscribe_messages=True, timeout=1.0
                    )
                    if msg and msg["type"] == "message":
                        data = json.loads(msg["data"])
                        await self.broadcast_local(data)
                except Exception as e:
                    logger.error("Ошибка Redis listener: %s", safe_error_message(e))
                    await asyncio.sleep(1)

            await pubsub.unsubscribe(ADMIN_CHANNEL)
            await pubsub.close()
            logger.info("Redis pub/sub listener остановлен (нет соединений)")
        except Exception as e:
            logger.error("Критическая ошибка Redis listener: %s", safe_error_message(e))


manager = ConnectionManager()