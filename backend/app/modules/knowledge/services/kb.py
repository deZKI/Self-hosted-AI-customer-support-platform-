"""Сервис KnowledgeBase.

Каждый запрос ограничен workspace: ``KnowledgeBase.workspace_id`` —
единственный источник правды после отвязки KB от агента. Параметра tenant нигде нет,
неявного создания KB тоже — агент попадает в KB только через
``Agent.kb_id``, выставляемый :meth:`KbService.bind_agent`.
"""

import logging
import shutil
from pathlib import Path

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import app.core.database as database
from app.modules.knowledge.constants import (
    EMBEDDING_FIELDS,
    UPDATABLE_FIELDS,
    UPLOAD_ROOT,
)
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.repositories import DocumentRepository, KnowledgeRepository, QaRepository
from app.integrations.qdrant.service import QdrantKbService, get_kb_collection_name, get_embedding_dimension
from app.integrations.redis.task_lock import TaskType, task_lock

logger = logging.getLogger(__name__)


class KbService:
    @staticmethod
    def _agent_service(session):
        # Обратная зависимость knowledge→agents: agents.scripted тянет
        # knowledge.exports на load — module-level AgentService дал бы цикл.
        from app.modules.agents.exports.services import AgentService

        return AgentService(session)

    def __init__(self, session: AsyncSession | None = None):
        self.session = session
        self.qdrant = QdrantKbService()

    async def _get_session(self) -> AsyncSession:
        if self.session:
            return self.session
        return database.AsyncSessionLocal()

    def _upload_dir(self, workspace_id: int, kb_id: str) -> Path:
        return UPLOAD_ROOT / str(workspace_id) / kb_id

    # ── чтение ────────────────────────────────────────────────────────────────

    async def get_by_id(self, kb_id: str) -> KnowledgeBase | None:
        """KB по id без фильтра workspace (сценарии агента в общей транзакции)."""
        if self.session is None:
            raise RuntimeError("KbService требует общую AsyncSession")
        return await KnowledgeRepository(self.session).get_by_id(kb_id)

    async def get_name_status_counts(
        self, kb_id: str
    ) -> tuple[str | None, str | None, int, int] | None:
        """Имя/статус KB и счётчики URL/файлов для payload агента."""
        from app.modules.knowledge.repositories import UrlRepository

        if self.session is None:
            raise RuntimeError("KbService требует общую AsyncSession")
        session = self.session
        kb_meta = await KnowledgeRepository(session).get_name_status(kb_id)
        if not kb_meta:
            return None
        kb_name, kb_status = kb_meta
        url_count = await UrlRepository(session).count_by_kb(kb_id)
        file_count = await DocumentRepository(session).count_files(kb_id)
        return kb_name, kb_status, url_count, file_count

    async def list_knowledge_bases(self, workspace_id: int) -> list[KnowledgeBase]:
        """Список KB workspace; чужие KB не возвращаются."""
        if not workspace_id:
            raise ValueError("workspace_id is required")
        async with await self._get_session() as session:
            return list(
                await KnowledgeRepository(session).list_by_workspace(workspace_id)
            )

    async def get_knowledge_base(
        self, kb_id: str, workspace_id: int
    ) -> KnowledgeBase | None:
        """Одна KB; из другого workspace — как отсутствующая."""
        if not workspace_id:
            raise ValueError("workspace_id is required")
        async with await self._get_session() as session:
            return await KnowledgeRepository(session).get_in_workspace(
                kb_id, workspace_id
            )

    async def get_kb_detail(self, kb_id: str, workspace_id: int) -> dict:
        """Конфиг, счётчики document/chunk и привязанный агент (или None)."""
        kb = await self.get_knowledge_base(kb_id, workspace_id)
        if not kb:
            raise ValueError("KB not found")

        async with await self._get_session() as session:
            docs = DocumentRepository(session)
            doc_count = await docs.count_in_kb(kb_id)
            ready_count = await docs.count_ready_in_kb(kb_id)
            chunk_count = await docs.count_chunks(kb_id)
            bound_agent = await self._agent_service(session).find_bound_meta(kb_id)

        return {
            "id": kb.id,
            "name": kb.name,
            "workspace_id": getattr(kb, "workspace_id", None),
            "embedding_provider": getattr(kb, "embedding_provider", None) or "jina",
            "embedding_model": kb.embedding_model,
            "embedding_base_url": getattr(kb, "embedding_base_url", None),
            "embedding_batch_size": getattr(kb, "embedding_batch_size", None) or 4,
            "embedding_dimension": getattr(kb, "embedding_dimension", None),
            "vector_backend": getattr(kb, "vector_backend", "qdrant"),
            "chunk_size": kb.chunk_size,
            "chunk_overlap": kb.chunk_overlap,
            "is_locked": bool(getattr(kb, "is_locked", False)),
            "status": str(getattr(kb, "status", "active")),
            "error_message": getattr(kb, "error_message", None),
            "document_count": doc_count or 0,
            "ready_document_count": ready_count or 0,
            "total_chunks": chunk_count or 0,
            "bound_agent": (
                {"id": bound_agent[0], "name": bound_agent[1]} if bound_agent else None
            ),
        }

    # ── запись ───────────────────────────────────────────────────────────────

    async def create_knowledge_base(
        self,
        workspace_id: int,
        name: str,
        *,
        embedding_provider: str,
        embedding_model: str,
        embedding_base_url: str | None,
        embedding_api_key: str | None,
        embedding_dimension: int,
        embedding_batch_size: int = 4,
        chunk_size: int = 512,
        chunk_overlap: int = 64,
    ) -> KnowledgeBase:
        """Создать KB в workspace и её Qdrant collection."""
        if not workspace_id:
            raise ValueError("workspace_id is required")

        async with await self._get_session() as session:
            repo = KnowledgeRepository(session)
            kb = KnowledgeBase(
                workspace_id=workspace_id,
                name=name,
                embedding_provider=embedding_provider,
                embedding_model=embedding_model,
                embedding_base_url=embedding_base_url,
                embedding_api_key=embedding_api_key,
                embedding_dimension=embedding_dimension,
                embedding_batch_size=embedding_batch_size,
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
                qdrant_collection="",
                status="active",
            )
            await repo.create(kb)

            kb_id_str = str(kb.id)
            object.__setattr__(kb, "qdrant_collection", get_kb_collection_name(kb_id_str))

            await self.qdrant.ensure_collection(kb_id_str, embedding_dimension)

            await session.commit()
            await repo.refresh(kb)
            return kb

    async def update_kb_config(
        self, kb_id: str, workspace_id: int, updates: dict
    ) -> KnowledgeBase:
        """Обновить конфиг KB."""
        from fastapi import HTTPException

        if not workspace_id:
            raise ValueError("workspace_id is required")

        async with await self._get_session() as session:
            repo = KnowledgeRepository(session)
            kb = await repo.get_in_workspace(kb_id, workspace_id)
            if not kb:
                raise ValueError("KB not found")

            if str(getattr(kb, "status", "active")) == "resetting":
                raise HTTPException(423, "KB is resetting, config changes locked")

            if bool(getattr(kb, "is_locked", False)):
                for field in EMBEDDING_FIELDS:
                    if field in updates:
                        raise HTTPException(
                            409,
                            "Embedding config locked (has chunks). Use reset first.",
                        )

            new_model = updates.get("embedding_model")
            if new_model and new_model != getattr(kb, "embedding_model", None):
                current_dim = getattr(kb, "embedding_dimension", None) or (
                    get_embedding_dimension(str(getattr(kb, "embedding_model", "")))
                )
                if get_embedding_dimension(str(new_model)) != current_dim:
                    chunk_count = await DocumentRepository(session).count_chunks(kb_id)
                    if chunk_count:
                        raise HTTPException(
                            409,
                            "Embedding model changes the vector dimension. "
                            "Use reset first.",
                        )

            for key, value in updates.items():
                if key in UPDATABLE_FIELDS:
                    object.__setattr__(kb, key, value)

            await session.commit()
            await repo.refresh(kb)
            return kb

    async def delete_knowledge_base(self, kb_id: str, workspace_id: int) -> None:
        """Удалить непривязанную KB: векторы, chunks, документы, файлы, строка."""
        from fastapi import HTTPException

        if not workspace_id:
            raise ValueError("workspace_id is required")

        async with await self._get_session() as session:
            repo = KnowledgeRepository(session)
            kb = await repo.get_in_workspace(kb_id, workspace_id)
            if not kb:
                logger.info("KB %s не в workspace %s; удалять нечего", kb_id, workspace_id)
                return

            agent_ref = await self._agent_service(session).find_binding_id(kb_id)
            if agent_ref:
                raise HTTPException(409, "KB is bound to an agent. Unbind it first.")

            await self.qdrant.delete_collection(kb_id)
            await self.qdrant.delete_qa_collection(kb_id)

            await repo.delete_chunks_for_kb(kb_id)
            await repo.delete_documents_for_kb(kb_id)
            await repo.delete_qa_for_kb(kb_id)

            upload_dir = self._upload_dir(workspace_id, kb_id)
            if upload_dir.exists():
                shutil.rmtree(upload_dir, ignore_errors=True)

            await repo.delete(kb)
            await session.commit()

    async def _reindex_qa_items(self, kb_id: str) -> None:
        """Пере-embed кураторских пар KB после удаления collection."""
        from app.modules.knowledge.services.qa import QaService

        try:
            async with await self._get_session() as session:
                items = await QaRepository(session).list_enabled(kb_id)
                service = QaService()
                for item in items:
                    item.embedding_hash = None
                    await service.sync_item(item, session)
                await session.commit()
        except Exception as error:
            logger.warning("Q&A reindex после reset пропущен для kb=%s: %s", kb_id, error)

    async def reset_knowledge_base(
        self,
        kb_id: str,
        workspace_id: int,
        *,
        embedding_provider: str | None = None,
        embedding_model: str,
        embedding_base_url: str | None,
        embedding_api_key: str | None = None,
        embedding_dimension: int,
        embedding_batch_size: int | None = None,
    ) -> dict:
        """Пересобрать collection с новой шириной и вернуть все документы в очередь."""
        from fastapi import HTTPException

        if not workspace_id:
            raise ValueError("workspace_id is required")

        async with await self._get_session() as session:
            repo = KnowledgeRepository(session)
            kb = await repo.get_in_workspace(kb_id, workspace_id)
            if not kb:
                raise ValueError("KB not found")
            if str(getattr(kb, "status", "active")) == "resetting":
                raise HTTPException(423, "Reset already in progress")
            object.__setattr__(kb, "status", "resetting")
            object.__setattr__(kb, "error_message", None)
            await session.commit()

        task_id = f"reset_{kb_id}"
        acquired, err = await task_lock.acquire_task(kb_id, TaskType.KB_RESET, task_id)
        if not acquired:
            async with await self._get_session() as session:
                kb = await KnowledgeRepository(session).get_by_id(kb_id)
                if kb:
                    object.__setattr__(kb, "status", "error")
                    object.__setattr__(kb, "error_message", f"Lock failed: {err}"[:500])
                await session.commit()
            raise HTTPException(423, f"Reset lock failed: {err}")

        try:
            await self.qdrant.delete_collection(kb_id)
            await self.qdrant.ensure_collection(kb_id, embedding_dimension)
            await self.qdrant.delete_qa_collection(kb_id)
            async with await self._get_session() as session:
                repo = KnowledgeRepository(session)
                await repo.delete_chunks_for_kb(kb_id)
                await DocumentRepository(session).mark_pending_for_kb(kb_id)

                kb = await repo.get_by_id(kb_id)
                if kb:
                    object.__setattr__(
                        kb,
                        "embedding_provider",
                        embedding_provider or getattr(kb, "embedding_provider", "jina"),
                    )
                    object.__setattr__(kb, "embedding_model", embedding_model)
                    object.__setattr__(kb, "embedding_base_url", embedding_base_url)
                    object.__setattr__(kb, "embedding_dimension", int(embedding_dimension))
                    if embedding_api_key is not None:
                        object.__setattr__(kb, "embedding_api_key", embedding_api_key)
                    if embedding_batch_size is not None:
                        object.__setattr__(
                            kb, "embedding_batch_size", int(embedding_batch_size)
                        )
                    object.__setattr__(kb, "is_locked", False)
                    object.__setattr__(kb, "status", "active")
                    object.__setattr__(kb, "error_message", None)
                await session.commit()

            async with await self._get_session() as session:
                doc_ids = await DocumentRepository(session).list_ids_for_kb(kb_id)

            await self._reindex_qa_items(kb_id)

            return {"status": "active", "kb_id": kb_id, "doc_ids": doc_ids}

        except Exception as e:
            async with await self._get_session() as session:
                kb = await KnowledgeRepository(session).get_by_id(kb_id)
                if kb:
                    object.__setattr__(kb, "status", "error")
                    object.__setattr__(kb, "error_message", str(e)[:500])
                    object.__setattr__(kb, "is_locked", False)
                await session.commit()
            raise
        finally:
            await task_lock.release_task(kb_id, task_id)

    # ── привязка ──────────────────────────────────────────────────────────────

    async def bind_agent(
        self, agent_id: str, workspace_id: int, kb_id: str | None
    ):
        """Привязать/перепривязать/отвязать KB агента; содержимое KB не трогаем."""
        from fastapi import HTTPException

        if not workspace_id:
            raise ValueError("workspace_id is required")

        async with await self._get_session() as session:
            agents = self._agent_service(session)
            kb_repo = KnowledgeRepository(session)
            agent = await agents.get_row_by_id(agent_id)
            if not agent:
                raise HTTPException(404, f"Agent {agent_id} not found")

            if kb_id is None:
                object.__setattr__(agent, "kb_id", None)
                await session.commit()
                await agents.refresh(agent)
                return agent

            kb = await kb_repo.get_in_workspace(kb_id, workspace_id)
            if not kb:
                raise HTTPException(404, "Knowledge base not found")

            if str(getattr(kb, "status", "active")) != "active":
                raise HTTPException(400, "KB is not active")

            if agent.kb_id == kb_id:
                return agent

            await agents.clear_stale_bindings(kb_id, agent_id)

            other_agent = await agents.find_other_live_binding(kb_id, agent_id)
            if other_agent:
                raise HTTPException(409, "KB is already bound to another agent")

            object.__setattr__(agent, "kb_id", kb_id)
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise HTTPException(409, "KB is already bound to another agent") from exc

            await agents.refresh(agent)
            logger.info(
                "KB %s привязана к агенту %s",
                kb_id,
                agent_id,
                extra={
                    "event": "knowledge.kb.bound",
                    "kb_id": kb_id,
                    "agent_id": agent_id,
                },
            )
            return agent

    async def unbind_kb_from_agents(self, kb_id: str) -> int:
        """Снять все привязки на *kb_id*. Returns: сколько очищено."""
        async with await self._get_session() as session:
            count = await self._agent_service(session).unbind_all_from_kb(kb_id)
            await session.commit()
            return count
