"""Сценарии управления агентами: Router → Service → Repository.

Commit/rollback только здесь (и в deps-сценариях доступа нет commit).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Sequence

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.entities import AgentMemberItem
from app.modules.workspaces.exports.services import QuotaInfo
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
from app.core.encryption import decrypt_api_key, encrypt_api_key
from app.integrations.llm.url_safety import validate_llm_base_url
from app.modules.agents.business_hours import (
    away_message as business_hours_away_message,
    config_payload as business_hours_config_payload,
)
from app.modules.agents.deps import (
    require_agent_admin,
    require_workspace_super_for_agent,
)
from app.modules.agents.models import Agent, AgentMember
from app.modules.agents.prompt_templates import (
    PERSONA_PRESETS,
    load_default_system_prompt,
)
from app.modules.agents.repository import AgentRepository
from app.modules.agents.scripted import fallback_mode
from app.modules.auth.exports.services import require_super_admin
from app.modules.auth.exports.services import AuthService
from app.modules.users.exports.services import AdminPrincipal as AdminUser


def as_utc(dt):
    """Нормализация datetime к UTC (naive → UTC)."""
    from datetime import timezone

    if not dt:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def mask_api_key(api_key: Optional[str]) -> Optional[str]:
    if not api_key or len(api_key) < 8:
        return None
    return f"{api_key[:3]}***{api_key[-4:]}"


def get_agent_plaintext_keys(agent: Agent) -> Optional[str]:
    """Расшифрованный API-ключ агента; для default — fallback из env."""
    stored_key = decrypt_api_key(agent.api_key)
    if stored_key:
        return stored_key
    if agent.id == settings.default_agent_id:
        return settings.deepseek_api_key
    return None


def build_agent_config(
    agent: Agent, *, kb_name: Optional[str] = None, kb_status: Optional[str] = None
) -> dict:
    """Сериализация агента; детали KB передаются снаружи."""
    # Обратная зависимость agents→chat (см. deps.enforce_signed_visitor_identity).
    from app.modules.chat.exports.services import identity_required

    api_key = get_agent_plaintext_keys(agent)
    deleted_at = getattr(agent, "deleted_at", None)
    is_active = bool(agent.is_active) and not deleted_at
    return {
        "id": agent.id,
        "workspace_id": agent.workspace_id,
        "name": agent.name,
        "description": agent.description,
        "avatar": getattr(agent, "avatar", None),
        "system_prompt": agent.system_prompt,
        "model": agent.model,
        "temperature": agent.temperature,
        "max_tokens": int(getattr(agent, "max_tokens", None) or DEFAULT_AGENT_MAX_TOKENS),
        "api_key_set": bool(api_key),
        "api_key_masked": mask_api_key(api_key),
        "api_base": agent.api_base,
        "provider_type": agent.provider_type,
        "azure_endpoint": agent.azure_endpoint,
        "azure_deployment_name": agent.azure_deployment_name,
        "azure_api_version": agent.azure_api_version,
        "anthropic_version": agent.anthropic_version,
        "google_project_id": agent.google_project_id,
        "google_region": agent.google_region,
        "provider_config": agent.provider_config,
        "configuration_error": None,
        "kb_id": agent.kb_id,
        "kb_name": kb_name,
        "kb_status": kb_status,
        "crawl_max_depth": agent.crawl_max_depth,
        "crawl_max_pages": agent.crawl_max_pages,
        "top_k": agent.top_k,
        "similarity_threshold": agent.similarity_threshold,
        "enable_context": agent.enable_context,
        "enable_auto_fetch": agent.enable_auto_fetch,
        "url_fetch_interval_days": agent.url_fetch_interval_days,
        "rate_limit_per_minute": agent.rate_limit_per_minute,
        "restricted_reply": agent.restricted_reply,
        "persona_type": agent.persona_type,
        "widget_title": agent.widget_title,
        "allowed_widget_origins": agent.allowed_widget_origins or [],
        "widget_color": agent.widget_color,
        "welcome_message": agent.welcome_message,
        "history_days": agent.history_days,
        "fixed_facts": getattr(agent, "fixed_facts", None),
        "business_hours": business_hours_config_payload(agent),
        "away_message": business_hours_away_message(agent),
        "ai_disclosure": getattr(agent, "ai_disclosure", None),
        "prechat_mode": getattr(agent, "prechat_mode", None) or "off",
        "fallback_mode": fallback_mode(agent),
        "webhook_url": getattr(agent, "webhook_url", None),
        "webhook_secret_set": bool(
            decrypt_api_key(getattr(agent, "webhook_secret", None))
        ),
        "identity_secret_set": identity_required(agent),
        "excluded_paths": list(getattr(agent, "excluded_paths", None) or []),
        "display_mode": getattr(agent, "display_mode", None) or "bubble",
        "inline_container": getattr(agent, "inline_container", None),
        "starters": list(getattr(agent, "starters", None) or []),
        "widget_cards": list(getattr(agent, "widget_cards", None) or []),
        "traffic_percentage": getattr(agent, "traffic_percentage", None)
        if getattr(agent, "traffic_percentage", None) is not None
        else 100,
        "is_active": is_active,
        "deleted_at": deleted_at,
        "purge_after": getattr(agent, "purge_after", None),
        "status": "deleted"
        if deleted_at
        else ("active" if agent.is_active else "inactive"),
        "url_count": 0,
        "file_count": 0,
        "active_session_count": 0,
        "visitor_count": 0,
        "created_at": agent.created_at,
        "updated_at": agent.updated_at,
    }


async def build_agent_config_with_stats(agent: Agent, db: AsyncSession) -> dict:
    """Payload агента, живые счётчики, имя/статус привязанной KB."""
    from app.modules.chat.exports.services import ChatSessionService
    from app.modules.knowledge.exports.services import KbService

    kb_name = None
    kb_status = None
    url_count = 0
    file_count = 0
    if getattr(agent, "kb_id", None):
        meta = await KbService(db).get_name_status_counts(str(agent.kb_id))
        if meta:
            kb_name, kb_status, url_count, file_count = meta

    config = build_agent_config(agent, kb_name=kb_name, kb_status=kb_status)
    sessions = ChatSessionService(db)
    config.update(
        {
            "url_count": url_count,
            "file_count": file_count,
            "active_session_count": await sessions.count_active_for_agent(agent.id),
            "visitor_count": await sessions.count_visitors_for_agent(agent.id),
        }
    )
    return config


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
            from app.modules.knowledge.exports.services import KbService

            kb = await KbService(self._session).get_by_id(str(agent.kb_id))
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

    async def delete_memberships_for_admin(self, admin_user_id: int) -> None:
        """Снять все AgentMember для админа (сценарий удаления пользователя)."""
        await self._repo.delete_all_memberships_for_admin(admin_user_id)

    async def get_row_by_id(self, agent_id: str):
        """ORM-строка для сценариев в общей транзакции (webhooks enqueue)."""
        return await self._repo.get_by_id(agent_id)

    async def list_rows_by_ids(self, agent_ids):
        """ORM-строки агентов для доставки webhooks в общей транзакции."""
        return await self._repo.list_by_ids(list(agent_ids))

    async def list_all(self):
        return await self._repo.list_all()

    async def list_with_auto_fetch(self):
        return await self._repo.list_with_auto_fetch()

    async def find_bound_meta(self, kb_id: str):
        return await self._repo.find_bound_meta(kb_id)

    async def find_binding_id(self, kb_id: str):
        return await self._repo.find_binding_id(kb_id)

    async def unbind_all_from_kb(self, kb_id: str) -> int:
        return await self._repo.unbind_all_from_kb(kb_id)

    async def map_bound_by_kb(self, kb_ids):
        return await self._repo.map_bound_by_kb(kb_ids)

    async def list_ids_in_workspace(self, workspace_id: int):
        return await self._repo.list_active_ids_in_workspace(workspace_id)

    async def list_member_agent_ids(self, admin_user_id: int):
        return await self._repo.list_member_agent_ids(admin_user_id)

    async def refresh(self, agent: Agent) -> None:
        await self._repo.refresh(agent)

    async def clear_stale_bindings(self, kb_id: str, keep_agent_id: str) -> None:
        await self._repo.clear_stale_bindings(kb_id, keep_agent_id)

    async def find_other_live_binding(self, kb_id: str, exclude_agent_id: str):
        return await self._repo.find_other_live_binding(kb_id, exclude_agent_id)
