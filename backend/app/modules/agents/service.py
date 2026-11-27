"""Сценарии управления агентами: Router → Service → Repository.

Commit/rollback только здесь (и в deps-сценариях доступа нет commit).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.entities import AgentMemberItem
from app.modules.workspaces.exports import QuotaInfo
from app.modules.agents.schemas import (
    AgentCreateRequest,
    AgentMemberCreateRequest,
    AgentUpdateRequest,
)
from app.core.config import (
    DEFAULT_AGENT_MAX_TOKENS,
    DEFAULT_AGENT_SIMILARITY_THRESHOLD,
    settings,
)
from app.core.encryption import encrypt_api_key
from app.integrations.llm.url_safety import validate_llm_base_url
from app.modules.agents.deps import (
    PERSONA_PRESETS,
    as_utc,
    build_agent_config,
    build_agent_config_with_stats,
    require_agent_admin,
    require_workspace_super_for_agent,
)
from app.modules.agents.models import Agent, AgentMember
from app.modules.agents.prompt_templates import load_default_system_prompt
from app.modules.agents.repository import AgentRepository
from app.modules.auth.exports import require_super_admin
from app.modules.auth.exports import AuthService
from app.modules.users.exports import AdminUser


class AgentService:
    """Бизнес-сценарии агентов и участников."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repo = AgentRepository(session)

    @property
    def repo(self) -> AgentRepository:
        return self._repo

    async def list_agents(self, current_user: AdminUser) -> Sequence[Agent]:
        if current_user.role == "super_admin":
            if not current_user.workspace_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Current admin has no workspace assigned",
                )
            return await self._repo.list_for_workspace(current_user.workspace_id)
        return await self._repo.list_active_for_member(current_user.id)

    async def create_agent(
        self, request: AgentCreateRequest, current_user: AdminUser
    ) -> Agent:
        require_super_admin(current_user)
        if not current_user.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current admin has no workspace assigned",
            )

        quota = await self._repo.get_or_create_quota(current_user.workspace_id)
        used_agents = await self._repo.count_active_in_workspace(
            current_user.workspace_id
        )
        if used_agents >= quota.max_agents:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Workspace agent limit reached (max {quota.max_agents})",
            )

        persona_type = request.persona_type or "general"
        system_prompt = request.system_prompt
        if not system_prompt and persona_type in PERSONA_PRESETS:
            system_prompt = PERSONA_PRESETS[persona_type]
        if not system_prompt:
            system_prompt = load_default_system_prompt()

        agent = Agent(
            workspace_id=current_user.workspace_id,
            name=request.name,
            description=request.description,
            system_prompt=system_prompt,
            model="deepseek-v4-flash",
            temperature=0.7,
            max_tokens=DEFAULT_AGENT_MAX_TOKENS,
            api_base="https://api.deepseek.com/v1",
            provider_type="deepseek",
            top_k=5,
            similarity_threshold=DEFAULT_AGENT_SIMILARITY_THRESHOLD,
            enable_context=False,
            persona_type=persona_type,
            widget_title=request.widget_title or request.name,
            welcome_message=request.welcome_message
            or "Здравствуйте! Чем могу помочь?",
        )
        if settings.deepseek_api_key:
            agent.api_key = encrypt_api_key(settings.deepseek_api_key)

        self._repo.add(agent)
        await self._session.commit()
        await self._repo.refresh(agent)
        return agent

    async def soft_delete_agent(
        self, agent_id: str, current_user: AdminUser
    ) -> dict[str, Any]:
        agent = await require_workspace_super_for_agent(
            self._session, agent_id, current_user, include_deleted=True
        )
        if getattr(agent, "deleted_at", None):
            if agent.kb_id:
                agent.kb_id = None
                agent.updated_at = datetime.now(timezone.utc)
                await self._session.commit()
            return {"success": True}
        now = datetime.now(timezone.utc)
        agent.is_active = False
        agent.deleted_at = now
        agent.purge_after = now + timedelta(days=7)
        # Отвязать KB в той же транзакции: UNIQUE kb_id иначе держит привязку 7 дней.
        agent.kb_id = None
        agent.updated_at = now
        await self._session.commit()
        return {
            "success": True,
            "deleted_at": agent.deleted_at,
            "purge_after": agent.purge_after,
        }

    async def restore_agent(
        self, agent_id: str, current_user: AdminUser
    ) -> Agent:
        agent = await require_workspace_super_for_agent(
            self._session, agent_id, current_user, include_deleted=True
        )
        purge_after = as_utc(agent.purge_after)
        if purge_after and purge_after <= datetime.now(timezone.utc):
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Agent purge window has expired",
            )
        agent.is_active = True
        agent.deleted_at = None
        agent.purge_after = None
        agent.updated_at = datetime.now(timezone.utc)
        await self._session.commit()
        await self._repo.refresh(agent)
        return agent

    async def pause_agent(
        self, agent_id: str, current_user: AdminUser
    ) -> Agent:
        agent = await require_workspace_super_for_agent(
            self._session, agent_id, current_user, include_deleted=True
        )
        if getattr(agent, "deleted_at", None):
            raise HTTPException(
                status_code=status.HTTP_410_GONE, detail="Agent is deleted"
            )
        if agent.is_active:
            agent.is_active = False
            agent.updated_at = datetime.now(timezone.utc)
            await self._session.commit()
            await self._repo.refresh(agent)
        return agent

    async def resume_agent(
        self, agent_id: str, current_user: AdminUser
    ) -> Agent:
        agent = await require_workspace_super_for_agent(
            self._session, agent_id, current_user, include_deleted=True
        )
        if getattr(agent, "deleted_at", None):
            raise HTTPException(
                status_code=status.HTTP_410_GONE, detail="Agent is deleted"
            )
        purge_after = as_utc(agent.purge_after)
        if purge_after and purge_after <= datetime.now(timezone.utc):
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Agent purge window has expired",
            )
        agent.is_active = True
        agent.deleted_at = None
        agent.purge_after = None
        agent.updated_at = datetime.now(timezone.utc)
        await self._session.commit()
        await self._repo.refresh(agent)
        return agent

    async def update_agent(
        self,
        agent_id: str,
        request: AgentUpdateRequest,
        current_user: AdminUser,
    ) -> Agent:
        agent = await require_agent_admin(self._session, agent_id, current_user)
        update_data = request.model_dump(exclude_unset=True)

        persona_type = update_data.get("persona_type")
        if persona_type and persona_type in PERSONA_PRESETS:
            update_data["system_prompt"] = PERSONA_PRESETS[persona_type]

        if "api_base" in update_data and update_data["api_base"]:
            ok, reason = validate_llm_base_url(update_data["api_base"])
            if not ok:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=reason,
                )

        for field, value in update_data.items():
            if field in (
                "api_key",
                "webhook_secret",
                "identity_secret",
            ) and isinstance(value, str):
                value = value.strip()
                if value:
                    value = encrypt_api_key(value)
            setattr(agent, field, value)

        await self._session.commit()
        await self._repo.refresh(agent)
        return agent

    async def list_members(
        self, agent_id: str, current_user: AdminUser
    ) -> list[AgentMemberItem]:
        await require_agent_admin(self._session, agent_id, current_user)
        rows = await self._repo.list_members_with_users(agent_id)
        return [
            AgentMemberItem(
                id=user.id,
                email=user.email,
                name=user.name,
                is_active=user.is_active,
                role=user.role,
                member_role=member.role,
            )
            for member, user in rows
        ]

    async def create_member(
        self,
        agent_id: str,
        request: AgentMemberCreateRequest,
        current_user: AdminUser,
    ) -> AgentMemberItem:
        agent = await require_workspace_super_for_agent(
            self._session, agent_id, current_user
        )
        user = await self._repo.get_user_by_email(request.email)
        auth_service = AuthService(self._session)
        if not user:
            if not request.password or len(request.password) < 8:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Password is required for new users",
                )
            user = await auth_service.create_admin(
                email=request.email,
                password=request.password,
                name=request.name or request.email,
                role=request.role,
                workspace_id=agent.workspace_id,
            )
        elif request.name:
            user.name = request.name

        if user.workspace_id != agent.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="User is not in the same workspace as agent",
            )

        member = await self._repo.get_member(agent_id, user.id)
        if member:
            member.role = request.role
        else:
            member = AgentMember(
                agent_id=agent_id, admin_user_id=user.id, role=request.role
            )
            self._repo.add(member)

        await self._session.commit()
        return AgentMemberItem(
            id=user.id,
            email=user.email,
            name=user.name,
            is_active=user.is_active,
            role=user.role,
            member_role=member.role,
        )

    async def delete_member(
        self, agent_id: str, admin_id: int, current_user: AdminUser
    ) -> dict[str, bool]:
        await require_workspace_super_for_agent(
            self._session, agent_id, current_user
        )
        if admin_id == current_user.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot remove yourself",
            )
        await self._repo.delete_member(agent_id, admin_id)
        await self._session.commit()
        return {"success": True}

    async def kb_status_payload(
        self, agent_id: str, current_user: AdminUser
    ) -> dict[str, Any]:
        agent = await require_agent_admin(self._session, agent_id, current_user)
        kb_payload = None
        kb = None
        if agent.kb_id:
            from app.modules.knowledge.exports import KnowledgeRepository

            kb = await KnowledgeRepository(self._session).get_by_id(agent.kb_id)
        if kb is not None:
            kb_payload = {
                "id": kb.id,
                "name": kb.name,
                "embedding_provider": getattr(kb, "embedding_provider", None)
                or "jina",
                "embedding_model": kb.embedding_model,
                "status": str(getattr(kb, "status", "active")),
            }
        return {
            "agent_id": agent_id,
            "kb_id": agent.kb_id,
            "kb_setup_completed": bool(
                agent.kb_id
                and kb is not None
                and str(getattr(kb, "status", "")) == "active"
            ),
            "kb": kb_payload,
        }

    async def get_quota_info(
        self, agent_id: str, current_user: AdminUser
    ) -> QuotaInfo:
        agent = await require_agent_admin(self._session, agent_id, current_user)
        existing = await self._repo.get_quota(agent.workspace_id)
        if existing:
            quota = existing
        else:
            # Новая строка квоты: commit на уровне сценария (не в репозитории).
            quota = await self._repo.get_or_create_quota(agent.workspace_id)
            await self._session.commit()
            await self._repo.refresh(quota)
        used_agents = await self._repo.count_active_in_workspace(agent.workspace_id)
        return QuotaInfo(
            max_agents=quota.max_agents,
            max_urls=quota.max_urls,
            max_files=quota.max_qa_items,
            max_total_text_mb=quota.max_total_text_mb,
            used_agents=used_agents,
            used_urls=quota.used_urls,
            used_files=quota.used_qa_items,
            used_total_text_mb=quota.used_total_text_mb,
            remaining_urls=max(0, quota.max_urls - quota.used_urls),
            remaining_files=max(0, quota.max_qa_items - quota.used_qa_items),
        )

    async def get_default_agent(self, current_user: AdminUser) -> Agent:
        if current_user.role == "super_admin":
            if not current_user.workspace_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Current admin has no workspace assigned",
                )
            agent = await self._repo.get_default_for_super_admin(
                current_user.workspace_id
            )
        else:
            agent = await self._repo.get_default_for_admin_member(current_user.id)
        if not agent:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No active agent found in your workspace or assignments",
            )
        return agent

    async def agent_config_with_stats(self, agent: Agent) -> dict:
        return await build_agent_config_with_stats(agent, self._session)

    def agent_config(self, agent: Agent) -> dict:
        return build_agent_config(agent)
