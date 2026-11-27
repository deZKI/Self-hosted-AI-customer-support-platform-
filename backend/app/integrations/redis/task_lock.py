"""Мьютекс задач — без гонок fetch и rebuild индекса"""

import asyncio
import logging
from typing import Any, Dict, Optional, Set
from datetime import datetime, timezone
from enum import Enum

logger = logging.getLogger(__name__)


class TaskType(str, Enum):
    """Тип задачи"""

    INDEX_REBUILD = "index_rebuild"
    URL_CRAWL = "url_crawl"
    URL_FETCH = "url_fetch"
    URL_REFETCH = "url_refetch"
    URL_DELETE = "url_delete"
    KB_RESET = "kb_reset"


class TaskLock:
    """Мьютекс задач.

    Запрещает конфликты:
    - во время rebuild индекса нельзя стартовать новый fetch
    - во время fetch нельзя стартовать rebuild индекса
    - у одного Agent только одна задача rebuild
    """

    def __init__(self):
        self._locks: Dict[str, asyncio.Lock] = {}
        self._active_tasks: Dict[str, Dict[str, Any]] = {}
        self._task_handles: Dict[str, Dict[str, asyncio.Task]] = {}
        self._pending_rebuild: Set[str] = set()
        self._cancelled_tasks: Dict[str, Set[str]] = {}
        self._lock_creation_lock = asyncio.Lock()  # Защита создания per-agent lock

    def _get_lock(self, agent_id: str) -> asyncio.Lock:
        """Блокировка per-agent (потокобезопасно)"""
        # Сначала пробуем уже существующий lock (без блокировки)
        if agent_id in self._locks:
            return self._locks[agent_id]
        # Если lock нет — создаём (сама операция под глобальным lock)
        # Важно: вызывающий код должен обеспечить корректный контекст
        lock = asyncio.Lock()
        self._locks[agent_id] = lock
        return lock

    async def _get_or_create_lock(self, agent_id: str) -> asyncio.Lock:
        """Получить или создать per-agent lock потокобезопасно"""
        if agent_id in self._locks:
            return self._locks[agent_id]
        async with self._lock_creation_lock:
            # Повторная проверка: другой coroutine мог взять lock, пока ждали
            if agent_id not in self._locks:
                self._locks[agent_id] = asyncio.Lock()
            return self._locks[agent_id]

    async def acquire_task(
        self, agent_id: str, task_type: TaskType, task_id: str
    ) -> tuple[bool, Optional[str]]:
        """Попытаться взять task lock.

        Args:
            agent_id: ID агента
            task_type: тип задачи
            task_id: уникальный ID задачи

        Returns:
            (success, error_message) — при успехе (True, None), иначе (False, текст ошибки)
        """
        lock = await self._get_or_create_lock(agent_id)
        async with lock:
            if agent_id not in self._active_tasks:
                self._active_tasks[agent_id] = {}

            active = self._active_tasks[agent_id]

            # Проверка конфликтов
            if task_type == TaskType.INDEX_REBUILD:
                # При rebuild индекса — нельзя, если идёт fetch
                crawl_tasks = [
                    t
                    for t in active.keys()
                    if t.startswith(("crawl_", "fetch_", "refetch_", "delete_"))
                ]
                if crawl_tasks:
                    return (
                        False,
                        f"有正在进行的抓取任务: {crawl_tasks[0]}，请等待完成后再重建索引",
                    )

                # Уже есть задача rebuild?
                rebuild_tasks = [t for t in active.keys() if t.startswith("rebuild_")]
                if rebuild_tasks:
                    return False, f"索引重建任务已在进行中: {rebuild_tasks[0]}"

            elif task_type in (
                TaskType.URL_CRAWL,
                TaskType.URL_FETCH,
                TaskType.URL_REFETCH,
            ):
                # При fetch — нельзя, если идёт rebuild или delete
                blocking_tasks = [
                    t for t in active.keys() if t.startswith(("rebuild_", "delete_"))
                ]
                if blocking_tasks:
                    return (
                        False,
                        f"任务正在进行中: {blocking_tasks[0]}，请等待完成后再开始抓取",
                    )

            elif task_type == TaskType.URL_DELETE:
                blocking_tasks = [
                    t for t in active.keys() if t.startswith(("rebuild_", "delete_"))
                ]
                if blocking_tasks:
                    return (
                        False,
                        f"任务正在进行中: {blocking_tasks[0]}，请等待完成后再删除",
                    )

            # Регистрация задачи (контракт: kb_task_status читает ``type``,
            # вызывающий ``get_active_tasks`` берёт keys() по task_id)
            active[task_id] = {
                "type": task_type.value,
                "started_at": datetime.now(timezone.utc),
            }
            logger.info(
            "Задача захвачена: %s для %s",
            task_id,
            agent_id,
            extra={"event": "task_lock.acquired", "job_id": task_id},
        )
            return True, None

    async def register_task_handle(
        self, agent_id: str, task_id: str, task: asyncio.Task
    ):
        """Сохранить handle asyncio.Task для реальной отмены."""
        lock = await self._get_or_create_lock(agent_id)
        async with lock:
            self._task_handles.setdefault(agent_id, {})[task_id] = task

    async def release_task(self, agent_id: str, task_id: str):
        """Освободить task lock.

        Args:
            agent_id: ID агента
            task_id: уникальный ID задачи
        """
        lock = await self._get_or_create_lock(agent_id)
        async with lock:
            if agent_id in self._active_tasks:
                if task_id in self._active_tasks[agent_id]:
                    del self._active_tasks[agent_id][task_id]
                    logger.info(
                        "Задача освобождена: %s для %s",
                        task_id,
                        agent_id,
                        extra={"event": "task_lock.released", "job_id": task_id},
                    )
            if agent_id in self._cancelled_tasks:
                self._cancelled_tasks[agent_id].discard(task_id)
                if not self._cancelled_tasks[agent_id]:
                    del self._cancelled_tasks[agent_id]
            if agent_id in self._task_handles:
                self._task_handles[agent_id].pop(task_id, None)
                if not self._task_handles[agent_id]:
                    del self._task_handles[agent_id]

            # Нужно ли запустить отложенный rebuild индекса
            if agent_id in self._pending_rebuild and not self._active_tasks.get(
                agent_id
            ):
                self._pending_rebuild.discard(agent_id)
                return True  # Флаг: нужен rebuild
        return False

    async def schedule_rebuild_after_tasks(self, agent_id: str):
        """Запланировать rebuild индекса после текущей задачи.

        Args:
            agent_id: ID агента
        """
        lock = await self._get_or_create_lock(agent_id)
        async with lock:
            self._pending_rebuild.add(agent_id)
            logger.info(
                "Запланирована перестройка индекса после текущих задач для %s",
                agent_id,
                extra={"event": "task_lock.rebuild_scheduled"},
            )

    def has_pending_rebuild(self, agent_id: str) -> bool:
        """Есть ли отложенный rebuild индекса"""
        return agent_id in self._pending_rebuild

    def get_active_tasks(self, agent_id: str) -> Dict[str, Dict[str, Any]]:
        """Список активных задач Agent.

        Форма: ``{task_id: {"type": <TaskType.value>, "started_at": datetime}}``.
        """
        return self._active_tasks.get(agent_id, {}).copy()

    def get_registered_task_ids(self, agent_id: str) -> Set[str]:
        """ID задач с зарегистрированным asyncio handle."""
        return set(self._task_handles.get(agent_id, {}).keys())

    def is_task_running(self, agent_id: str, task_type: TaskType) -> bool:
        """Идёт ли задача данного типа"""
        if agent_id not in self._active_tasks:
            return False

        prefix_map = {
            TaskType.INDEX_REBUILD: "rebuild_",
            TaskType.URL_CRAWL: "crawl_",
            TaskType.URL_FETCH: "fetch_",
            TaskType.URL_REFETCH: "refetch_",
            TaskType.URL_DELETE: "delete_",
        }
        prefix = prefix_map.get(task_type, "")
        return any(t.startswith(prefix) for t in self._active_tasks[agent_id])

    def has_any_active_task(self, agent_id: str) -> bool:
        """Есть ли активные задачи"""
        return bool(self._active_tasks.get(agent_id))

    async def cancel_tasks(
        self, agent_id: str, task_types: Optional[Set[TaskType]] = None
    ) -> list[str]:
        """Пометить активные задачи agent как отменённые."""
        lock = await self._get_or_create_lock(agent_id)
        async with lock:
            active = self._active_tasks.get(agent_id, {})
            task_handles = self._task_handles.get(agent_id, {})
            if not active and not task_handles:
                return []

            prefix_map = {
                TaskType.INDEX_REBUILD: "rebuild_",
                TaskType.URL_CRAWL: "crawl_",
                TaskType.URL_FETCH: "fetch_",
                TaskType.URL_REFETCH: "refetch_",
                TaskType.URL_DELETE: "delete_",
            }
            prefixes = {
                prefix_map[task_type]
                for task_type in (task_types or set(prefix_map.keys()))
                if task_type in prefix_map
            }
            task_handles = self._task_handles.get(agent_id, {})
            cancellable_task_ids = set(active.keys()) | set(task_handles.keys())
            cancelled = [
                task_id
                for task_id in cancellable_task_ids
                if any(task_id.startswith(prefix) for prefix in prefixes)
            ]
            if cancelled:
                self._cancelled_tasks.setdefault(agent_id, set()).update(cancelled)
                for task_id in cancelled:
                    task = task_handles.get(task_id)
                    if task and not task.done():
                        task.cancel()
            return cancelled

    def is_cancelled(self, agent_id: str, task_id: str) -> bool:
        """Помечена ли задача как отменённая."""
        return task_id in self._cancelled_tasks.get(agent_id, set())


# Глобальный экземпляр task lock
task_lock = TaskLock()
