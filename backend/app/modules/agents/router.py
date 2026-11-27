"""Управление агентами, публичная конфиг виджета, квота и список моделей."""

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    status,
    Request,
)
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, delete, or_
from typing import Any, Dict, Optional
import json
from datetime import datetime, timedelta, timezone

from app.core.database import get_db
from app.core.config import DEFAULT_AGENT_MAX_TOKENS, DEFAULT_AGENT_SIMILARITY_THRESHOLD, settings
from app.core.logging import safe_error_message
from app.modules.auth.router import (
    get_current_admin,
    require_admin_or_super_admin,
    require_chat_operator,
    require_super_admin,
)
from app.modules.agents.models import Agent, AgentMember
from app.modules.knowledge.models import KnowledgeBase
from app.modules.workspaces.models import WorkspaceQuota
from app.modules.users.models import AdminUser
from app.api.schemas import (
    AgentConfig,
    AgentCreateRequest,
    AgentListResponse,
    AgentUpdateRequest,
    AgentMemberCreateRequest,
    AgentMemberItem,
    AgentMemberListResponse,
    ModelsListRequest,
    QuotaInfo,
)
from app.core.encryption import encrypt_api_key, decrypt_api_key
from app.integrations.llm import get_llm_service
from app.integrations.llm.exceptions import InvalidLLMConfigError, LLMError
from app.integrations.llm.url_safety import validate_llm_base_url
from app.modules.auth.service import AuthService
from app.modules.chat.business_hours import (
    away_message as business_hours_away_message,
    config_payload as business_hours_config_payload,
    is_online,
)
from app.modules.chat.visitor_identity import (
    identity_required,
)
import os

from app.modules.agents.deps import (
    PERSONA_PRESETS,
    _non_empty_str,
    as_utc,
    build_agent_config,
    build_agent_config_with_stats,
    logger,
    require_agent_admin,
    require_workspace_super_for_agent,
)

router = APIRouter(prefix="/api/v1")

# ========== Управление агентами ==========


@router.get("/agents", response_model=AgentListResponse)
async def list_agents(
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    query = select(Agent).where(
        or_(Agent.purge_after.is_(None), Agent.purge_after > datetime.now(timezone.utc))
    )
    if current_user.role == "super_admin":
        # super_admin: нужен workspace_id и фильтр по workspace
        if not current_user.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current admin has no workspace assigned",
            )
        query = query.where(Agent.workspace_id == current_user.workspace_id)
    else:
        # admin/support агента: по членству и только активные неудалённые
        query = query.join(AgentMember).where(
            AgentMember.admin_user_id == current_user.id,
            Agent.is_active == True,
            Agent.deleted_at.is_(None),
        )
    result = await db.execute(
        query.order_by(Agent.deleted_at, Agent.created_at, Agent.id)
    )
    agents = result.scalars().all()
    return AgentListResponse(
        agents=[await build_agent_config_with_stats(agent, db) for agent in agents],
        total=len(agents),
    )


@router.post("/agents", response_model=AgentConfig, status_code=status.HTTP_201_CREATED)
async def create_agent(
    request: AgentCreateRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    # Создавать агентов могут только super_admin workspace
    require_super_admin(current_user)

    if not current_user.workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current admin has no workspace assigned",
        )

    # Квота workspace и лимит max_agents
    quota_result = await db.execute(
        select(WorkspaceQuota).where(
            WorkspaceQuota.workspace_id == current_user.workspace_id
        )
    )
    quota = quota_result.scalar_one_or_none()
    if not quota:
        quota = WorkspaceQuota(workspace_id=current_user.workspace_id)
        db.add(quota)
        await db.flush()

    # Активные неудалённые агенты в workspace
    agent_count_result = await db.execute(
        select(func.count(Agent.id)).where(
            Agent.workspace_id == current_user.workspace_id,
            Agent.is_active == True,
            Agent.deleted_at.is_(None),
        )
    )
    used_agents = agent_count_result.scalar() or 0
    if used_agents >= quota.max_agents:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Workspace agent limit reached (max {quota.max_agents})",
        )

    from app.modules.agents.prompt_templates import load_default_system_prompt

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

    db.add(agent)
    # AgentMember для super_admin автоматически больше не создаём
    # super_admin: авторизация по workspace (agent.workspace_id == admin.workspace_id)
    # Членство в агенте — явно через /agents/{id}/members
    await db.commit()
    await db.refresh(agent)
    return await build_agent_config_with_stats(agent, db)


# 3d: один handler, два маршрута. `/agent?agent_id=` — историческая форма SPA;
# `/agents/{agent_id}` — REST-вид; раньше был 405, т.к. совпадал только DELETE.
@router.get("/agent", response_model=AgentConfig)
@router.get("/agents/{agent_id}", response_model=AgentConfig)
async def get_agent(
    agent_id: str,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    agent = await require_agent_admin(db, agent_id, current_user)
    return await build_agent_config_with_stats(agent, db)


@router.delete("/agents/{agent_id}")
async def deactivate_agent(
    agent_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    # Удалять агентов может только super_admin workspace
    agent = await require_workspace_super_for_agent(
        db, agent_id, current_user, include_deleted=True
    )
    if getattr(agent, "deleted_at", None):
        # Уже удалён: всё равно снять устаревшую привязку — UNIQUE `kb_id`
        # иначе блокирует KB до purge job.
        if agent.kb_id:
            agent.kb_id = None
            agent.updated_at = datetime.now(timezone.utc)
            await db.commit()
        return {"success": True}
    now = datetime.now(timezone.utc)
    agent.is_active = False
    agent.deleted_at = now
    agent.purge_after = now + timedelta(days=7)
    # Отвязать KB в той же транзакции: при soft delete UNIQUE `kb_id` держит
    # привязку 7 дней. Очищается только указатель; KB, документы и chunks — без изменений.
    agent.kb_id = None
    agent.updated_at = now
    await db.commit()
    return {
        "success": True,
        "deleted_at": agent.deleted_at,
        "purge_after": agent.purge_after,
    }


@router.post("/agents/{agent_id}:restore", response_model=AgentConfig)
async def restore_agent(
    agent_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    # Восстанавливать может только super_admin workspace
    agent = await require_workspace_super_for_agent(
        db, agent_id, current_user, include_deleted=True
    )
    purge_after = as_utc(agent.purge_after)
    if purge_after and purge_after <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_410_GONE, detail="Agent purge window has expired"
        )
    agent.is_active = True
    agent.deleted_at = None
    agent.purge_after = None
    agent.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(agent)
    return await build_agent_config_with_stats(agent, db)

@router.post("/agents/{agent_id}:pause", response_model=AgentConfig)
async def pause_agent(
    agent_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Пауза: чат стоп, настройки и привязка KB сохраняются."""
    agent = await require_workspace_super_for_agent(
        db, agent_id, current_user, include_deleted=True
    )
    # Удалённого агента возвращают только через `:restore`.
    if getattr(agent, "deleted_at", None):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Agent is deleted")
    if agent.is_active:
        agent.is_active = False
        agent.updated_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(agent)
    # `deleted_at`/`purge_after` NULL, `kb_id` на месте: пауза ≠ отвязка.
    # Идемпотентно: повторная пауза — no-op 200.
    return await build_agent_config_with_stats(agent, db)

@router.post("/agents/{agent_id}:resume", response_model=AgentConfig)
async def resume_agent(
    agent_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Снять паузу; удалённый — только через `:restore`."""
    agent = await require_workspace_super_for_agent(
        db, agent_id, current_user, include_deleted=True
    )
    if getattr(agent, "deleted_at", None):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Agent is deleted")
    purge_after = as_utc(agent.purge_after)
    if purge_after and purge_after <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_410_GONE, detail="Agent purge window has expired"
        )
    agent.is_active = True
    agent.deleted_at = None
    agent.purge_after = None
    agent.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(agent)
    return await build_agent_config_with_stats(agent, db)


@router.put("/agent", response_model=AgentConfig)
async def update_agent(
    agent_id: str,
    request: AgentUpdateRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    # Настройки — agent admin или super admin workspace
    agent = await require_agent_admin(db, agent_id, current_user)

    update_data = request.model_dump(exclude_unset=True)

    # system_prompt из persona_type (только пресеты)
    persona_type = update_data.get("persona_type")
    if persona_type and persona_type in PERSONA_PRESETS:
        update_data["system_prompt"] = PERSONA_PRESETS[persona_type]

    # SSRF: base URL LLM от оператора (Authorization не на internal/metadata).
    # Пустой api_base очищает поле.
    if "api_base" in update_data and update_data["api_base"]:
        ok, reason = validate_llm_base_url(update_data["api_base"])
        if not ok:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=reason,
            )

    for field, value in update_data.items():
        # Секреты — Fernet at rest; пустая строка сбрасывает значение, как у api_key.
        if field in (
            "api_key",
            "webhook_secret",
            # #46: the HMAC key is a credential like any other.
            "identity_secret",
        ) and isinstance(
            value, str
        ):
            value = value.strip()
            if value:
                value = encrypt_api_key(value)
        setattr(agent, field, value)

    await db.commit()
    await db.refresh(agent)

    return await build_agent_config_with_stats(agent, db)


@router.get("/agents/{agent_id}/members", response_model=AgentMemberListResponse)
async def list_agent_members(
    agent_id: str,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    await require_agent_admin(db, agent_id, current_user)
    result = await db.execute(
        select(AgentMember, AdminUser)
        .join(AdminUser, AdminUser.id == AgentMember.admin_user_id)
        .where(AgentMember.agent_id == agent_id)
        .order_by(AgentMember.id.asc())
    )
    members = [
        AgentMemberItem(
            id=user.id,
            email=user.email,
            name=user.name,
            is_active=user.is_active,
            role=user.role,
            member_role=member.role,
        )
        for member, user in result.all()
    ]
    return AgentMemberListResponse(members=members, total=len(members))


@router.post(
    "/agents/{agent_id}/members",
    response_model=AgentMemberItem,
    status_code=status.HTTP_201_CREATED,
)
async def create_agent_member(
    agent_id: str,
    request: AgentMemberCreateRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    # Добавлять участников — только super admin workspace
    agent = await require_workspace_super_for_agent(db, agent_id, current_user)

    result = await db.execute(select(AdminUser).where(AdminUser.email == request.email))
    user = result.scalar_one_or_none()
    auth_service = AuthService(db)
    if not user:
        if not request.password or len(request.password) < 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Password is required for new users",
            )
        # Новый пользователь в workspace агента
        user = await auth_service.create_admin(
            email=request.email,
            password=request.password,
            name=request.name or request.email,
            role=request.role,
            workspace_id=agent.workspace_id,
        )
    elif request.name:
        user.name = request.name
    # Пользователь должен быть в том же workspace
    if user.workspace_id != agent.workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User is not in the same workspace as agent",
        )

    member_result = await db.execute(
        select(AgentMember).where(
            AgentMember.agent_id == agent_id,
            AgentMember.admin_user_id == user.id,
        )
    )
    member = member_result.scalar_one_or_none()
    if member:
        member.role = request.role
    else:
        member = AgentMember(
            agent_id=agent_id, admin_user_id=user.id, role=request.role
        )
        db.add(member)

    await db.commit()
    return AgentMemberItem(
        id=user.id,
        email=user.email,
        name=user.name,
        is_active=user.is_active,
        role=user.role,
        member_role=member.role,
    )


@router.delete("/agents/{agent_id}/members/{admin_id}")
async def delete_agent_member(
    agent_id: str,
    admin_id: int,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    # Удалять участников — только super admin workspace
    await require_workspace_super_for_agent(db, agent_id, current_user)
    if admin_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot remove yourself"
        )
    await db.execute(
        delete(AgentMember).where(
            AgentMember.agent_id == agent_id,
            AgentMember.admin_user_id == admin_id,
        )
    )
    await db.commit()
    return {"success": True}


# ========== Статус KB (производный) ==========

@router.get("/agent:kb-status")
async def kb_status(
    agent_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Производный статус KB: истина — только привязанная активная KB.

    `kb_setup_completed` из `agent.kb_id` и статуса строки KB; legacy boolean не читаем.
    """
    agent = await require_agent_admin(db, agent_id, current_user)

    kb_payload = None
    kb = None
    if agent.kb_id:
        kb = (
            await db.execute(
                select(KnowledgeBase).where(KnowledgeBase.id == agent.kb_id)
            )
        ).scalar_one_or_none()

    if kb is not None:
        kb_payload = {
            "id": kb.id,
            "name": kb.name,
            "embedding_provider": getattr(kb, "embedding_provider", None) or "jina",
            "embedding_model": kb.embedding_model,
            "status": str(getattr(kb, "status", "active")),
        }

    return {
        "agent_id": agent_id,
        "kb_id": agent.kb_id,
        "kb_setup_completed": bool(
            agent.kb_id and kb is not None and str(getattr(kb, "status", "")) == "active"
        ),
        "kb": kb_payload,
    }

@router.get("/quota", response_model=QuotaInfo)
async def get_quota(
    agent_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Информация о квоте"""
    agent = await require_agent_admin(db, agent_id, current_user)

    # Квота
    quota_result = await db.execute(
        select(WorkspaceQuota).where(WorkspaceQuota.workspace_id == agent.workspace_id)
    )
    quota = quota_result.scalar_one_or_none()

    if not quota:
        quota = WorkspaceQuota(workspace_id=agent.workspace_id)
        db.add(quota)
        await db.commit()
        await db.refresh(quota)

    agent_count_result = await db.execute(
        select(func.count(Agent.id)).where(
            Agent.workspace_id == agent.workspace_id,
            Agent.is_active == True,
            Agent.deleted_at.is_(None),
        )
    )
    used_agents = agent_count_result.scalar() or 0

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


# ========== Эндпоинт агента по умолчанию ==========


@router.get("/agent:default", response_model=AgentConfig)
async def get_default_agent(
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    query = select(Agent).where(Agent.is_active == True, Agent.deleted_at.is_(None))

    # super_admin: нужен workspace_id, без fallback по membership
    if current_user.role == "super_admin":
        if not current_user.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current admin has no workspace assigned",
            )
        query = query.where(Agent.workspace_id == current_user.workspace_id)
    else:
        # admin агента: фильтр по membership с ролью admin
        query = query.join(AgentMember).where(
            AgentMember.admin_user_id == current_user.id,
            AgentMember.role == "admin",
        )

    result = await db.execute(query.order_by(Agent.created_at).limit(1))
    agent = result.scalar_one_or_none()

    if not agent:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active agent found in your workspace or assignments",
        )

    return build_agent_config(agent)


# ========== Список моделей ==========


@router.post("/models:list")
async def list_available_models(
    request: ModelsListRequest,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Список доступных моделей.

    По типу провайдера и API Key.
    """
    from app.integrations.llm import OpenAINativeProvider

    api_key = request.api_key

    # Если есть agent_id — после проверки прав берём сохранённый API Key
    if not api_key and request.agent_id:
        agent = await require_agent_admin(db, request.agent_id, current_user)
        if agent.api_key:
            api_key = decrypt_api_key(agent.api_key)

    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="API key is required"
        )

    try:
        if request.provider_type == "openai_native":
            models = await OpenAINativeProvider.list_models(api_key)
        elif request.provider_type == "deepseek":
            models = await OpenAINativeProvider.list_models(
                api_key,
                base_url="https://api.deepseek.com/v1",
                model_prefixes=("deepseek-",),
            )
        elif request.provider_type == "google":
            models = await OpenAINativeProvider.list_models(
                api_key,
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                model_prefixes=("gemini-", "gemma-"),
            )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported provider type: {request.provider_type}",
            )

        return {"models": models}

    except Exception as e:
        logger.error("Не удалось получить список моделей для %s: %s", request.provider_type, safe_error_message(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch models: {str(e)}",
        )


@router.post("/agent:test-ai-api")
async def test_ai_api(
    agent_id: str,
    payload: Optional[AgentUpdateRequest] = None,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Проверка доступности AI API"""
    agent = await require_agent_admin(db, agent_id, current_user)

    raw_api_key = (
        payload.api_key if payload and payload.api_key is not None else agent.api_key
    )
    if not raw_api_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="API key not configured"
        )

    try:
        folder_id = None
        if payload and payload.provider_config:
            folder_id = payload.provider_config.get("folder_id") or payload.provider_config.get(
                "yandex_folder_id"
            )

        llm = get_llm_service(
            agent,
            use_mock=False,
            api_key=decrypt_api_key(raw_api_key),
            api_base=payload.api_base
            if payload and payload.api_base is not None
            else agent.api_base,
            model=payload.model
            if payload and payload.model is not None
            else agent.model,
            provider_type=payload.provider_type
            if payload and payload.provider_type is not None
            else agent.provider_type,
            folder_id=folder_id,
        )
        messages = [{"role": "user", "content": "Hello"}]

        response_chunks = []
        async for chunk in llm.chat_completion(
            messages=messages, system_prompt="You are a helpful assistant.", stream=True
        ):
            response_chunks.append(chunk)
            break

        return {"success": True, "message": "AI API connection successful"}
    except (InvalidLLMConfigError, LLMError, ValueError) as e:
        logger.error("Тест AI API не удался: %s", safe_error_message(e))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"AI API test failed: {e}",
        )
    except Exception as e:
        logger.error("Тест AI API не удался: %s", safe_error_message(e))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="AI API test failed",
        )


# ========== Публичные эндпоинты конфигурации ==========


def resolve_public_origin(request: Request) -> str:
    """Публичный origin (единственное правило).

    Одно правило origin для всех публичных неаутентифицированных поверхностей:
    адрес, который видят посетители, никогда не hostname контейнера.
    `config:public` и `/agents/{id}/embed.js` делят этот helper намеренно —
    два правила origin дали бы два ответа на «что скопировал оператор?».

    Приоритет (выше — раньше):

    1. `PUBLIC_BASE_URL` — что оператор считает адресом для посетителей. Всегда
       побеждает, в т.ч. над `X-Forwarded-Host`: раз задали — значит так задумано;
       прокси не должен тихо переопределять единственное явное значение.
    2. `X-Forwarded-Host` (+ `X-Forwarded-Proto` для схемы).
    3. Заголовок `Host` запроса — это `localhost:…` при прямом заходе на `:8000`
       (как раз случай, для которого нужен `PUBLIC_BASE_URL`).
    4. `http://localhost:8000` — ответ zero-config.
    """
    explicit = (settings.public_base_url or "").strip().rstrip("/")
    if explicit:
        # Без схемы — хост; посетители идут по TLS.
        if "://" not in explicit:
            explicit = f"https://{explicit}"
        return explicit

    host = (
        request.headers.get("X-Forwarded-Host")
        or request.headers.get("Host")
        or "localhost:8000"
    )
    forwarded_proto = request.headers.get("X-Forwarded-Proto")
    if forwarded_proto:
        scheme = forwarded_proto
    else:
        scheme = "https" if request.url.scheme == "https" else "http"

    return f"{scheme}://{host}"


@router.get("/config:public")
async def get_public_config(
    request: Request,
    agent_id: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    """Публичная конфигурация: адрес сервера и дефолтные настройки Widget.
    """
    # Та же origin-логика, что у `/agents/{id}/embed.js` (forwarded host).
    api_base = resolve_public_origin(request)
    # Меняем только схему — host/port остаются от API.
    ws_base = (
        "wss://" if api_base.startswith("https://") else "ws://"
    ) + api_base.split("://", 1)[1]

    query = select(Agent).where(Agent.is_active == True)
    if agent_id:
        query = query.where(Agent.id == agent_id)
    else:
        query = query.order_by(Agent.created_at).limit(1)

    result = await db.execute(query)
    agent = result.scalar_one_or_none()

    # #43 / C2+C6: `online` на каждый запрос из business hours агента —
    # виджет не отдаёт устаревший статус. Перечитывание на каждый page load;
    # долгого кэша нет, фоновая перезапись кэша была бы вторым source of truth.
    return {
        "api_base": api_base,
        "ws_base": ws_base,
        "default_agent_id": agent.id if agent else None,
        "widget_title": agent.widget_title if agent else None,
        "widget_color": agent.widget_color if agent else None,
        "welcome_message": agent.welcome_message if agent else None,
        # Без `business_hours` — всегда online (текущее поведение).
        "online": is_online(agent) if agent else True,
        "business_hours": business_hours_config_payload(agent) if agent else None,
        "away_message": business_hours_away_message(agent) if agent else None,
        # #41: ai_disclosure дословно (текст оператора); виджет локализует только
        # подпись. Нет поля — не рендерим. `prechat_mode`: off | optional | required.
        "ai_disclosure": _non_empty_str(getattr(agent, "ai_disclosure", None))
        if agent
        else None,
        "prechat_mode": (getattr(agent, "prechat_mode", None) or "off")
        if agent
        else "off",
        # Виджет показывает «нужна идентификация» до сообщения, а не 403 после.
        # Секретов нет: флаг уже следует из поведения 403.
        "identity_required": identity_required(agent) if agent else False,
        # Опциональный брендинг для хост-страниц (additive, без breaking).
        "app_name": settings.app_name,
        "app_logo_url": settings.app_logo_url or None,
        "app_favicon_url": settings.app_favicon_url or None,
    }

# --- #40: the install surface ------------------------------------------------

EMBED_JS_CACHE_SECONDS = 300
# Путь к собранному бандлу виджета. `npm run sync-widget` кладёт туда же байты,
# что `/sdk.js`. Нет файла — сломанный деплой, не 500 (ниже).
# router.py в app/modules/agents/; static/ — backend/static/.
WIDGET_BUNDLE_PATH = os.path.join(
    os.path.dirname(
        os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
    ),
    "static",
    "sdk.js",
)


def build_embed_config(agent: Agent, api_base: str) -> Dict[str, Any]:
    """Литерал конфига в `embed.js`.

    Ключи постоянны для хоста: не из `window.location` посетителя — одинаково за proxy,
    без ложного `localhost`.
    """
    display_mode = getattr(agent, "display_mode", None) or "bubble"
    if display_mode not in ("bubble", "inline", "iframe"):
        display_mode = "bubble"

    excluded_paths = [
        path
        for path in (getattr(agent, "excluded_paths", None) or [])
        if isinstance(path, str) and path
    ]
    allowed_domains = [
        origin
        for origin in (getattr(agent, "allowed_widget_origins", None) or [])
        if isinstance(origin, str) and origin
    ]
    starters = [
        starter
        for starter in (getattr(agent, "starters", None) or [])
        if isinstance(starter, dict) and starter
    ]
    cards = [
        card
        for card in (getattr(agent, "widget_cards", None) or [])
        if isinstance(card, dict) and card
    ]

    traffic = getattr(agent, "traffic_percentage", None)
    try:
        traffic_percentage = int(traffic)
    except (TypeError, ValueError):
        traffic_percentage = 100
    traffic_percentage = max(0, min(100, traffic_percentage))

    inline_container = getattr(agent, "inline_container", None)

    return {
        "agent_id": agent.id,
        "api_base": api_base,
        "allowed_domains": allowed_domains,
        "excluded_paths": excluded_paths,
        "display_mode": display_mode,
        "starters": starters,
        "cards": cards,
        "traffic_percentage": traffic_percentage,
        # Только если оператор задал — иначе дефолт виджета (`#basjoo-chat`).
        "inline_container": inline_container if inline_container else None,
    }


@router.get("/agents/{agent_id}/embed.js")
async def get_agent_embed_script(
    agent_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """SSR-скрипт установки виджета (#40).

    Без auth: `<script src>` не несёт bearer. Всё нужное виджету зашито литералами —
    оператор копирует ОДИН тег без inline-конфига; байты одинаковы для всех
    посетителей на одном host (поэтому ответ кэшируем).

    Нет бандла — сломанный деплой, не 500: host-страница должна жить, тело
    деградирует до читаемого `console.error`.
    """
    result = await db.execute(select(Agent).where(Agent.id == agent_id))
    agent = result.scalar_one_or_none()

    if not agent or getattr(agent, "deleted_at", None):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found"
        )

    config = build_embed_config(agent, resolve_public_origin(request))

    try:
        with open(WIDGET_BUNDLE_PATH, "r", encoding="utf-8") as bundle_file:
            bundle = bundle_file.read()
    except OSError as exc:
        # Сломанный деплой не ломает host-страницу и не выглядит как 500 в Network.
        logger.error(
            "Widget bundle недоступен для /agents/%s/embed.js: %s",
            agent_id,
            safe_error_message(exc),
        )
        bundle = (
            "// Basjoo: the widget bundle is missing on the server, so the chat "
            "did not start.\n"
            "console.error('Basjoo: the widget bundle could not be loaded from "
            "the server. Rebuild it with `npm run sync-widget` in the Basjoo "
            "repository, then reload this page.');\n"
        )

    body = f"window.__BASJOO_CONFIG__ = {json.dumps(config, ensure_ascii=False)};\n" + bundle

    return Response(
        content=body,
        media_type="application/javascript",
        headers={
            "Cache-Control": f"public, max-age={EMBED_JS_CACHE_SECONDS}",
        },
    )

# ========== Эндпоинты управления сессиями ==========
