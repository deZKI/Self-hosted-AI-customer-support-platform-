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
from typing import Any, Dict, Optional
import json
import os

from app.core.database import get_db
from app.core.config import settings
from app.core.logging import safe_error_message
from app.modules.auth.exports.services import (
    get_current_admin,
    require_admin_or_super_admin,
    require_chat_operator,
)
from app.modules.agents.models import Agent, Procedure
from app.modules.agents.procedure_repository import ProcedureRepository
from app.modules.agents.repository import AgentRepository
from app.modules.agents.service import AgentService
from app.modules.users.exports.services import AdminPrincipal as AdminUser
from app.modules.agents.entities import (
    AgentConfig,
    AgentMemberItem,
    ProcedurePayload,
)
from app.modules.workspaces.exports.services import QuotaInfo
from app.modules.agents.schemas import (
    AgentCreateRequest,
    AgentListResponse,
    AgentUpdateRequest,
    AgentMemberCreateRequest,
    AgentMemberListResponse,
    FixedFactsRequest,
    FixedFactsResponse,
    ModelsListRequest,
    ProcedureCreateRequest,
    ProcedureListResponse,
    ProcedureUpdateRequest,
)
from app.core.encryption import decrypt_api_key
from app.integrations.llm import get_llm_service
from app.integrations.llm.exceptions import InvalidLLMConfigError, LLMError
from app.modules.agents.business_hours import (
    away_message as business_hours_away_message,
    config_payload as business_hours_config_payload,
    is_online,
)
from app.modules.chat.exports.services import identity_required

from app.modules.agents.deps import (
    _non_empty_str,
    logger,
    require_agent_admin,
)

router = APIRouter(prefix="/api/v1")

# ========== Управление агентами ==========


@router.get("/agents", response_model=AgentListResponse)
async def list_agents(
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    service = AgentService(db)
    agents = await service.list_agents(current_user)
    return AgentListResponse(
        agents=[await service.agent_config_with_stats(agent) for agent in agents],
        total=len(agents),
    )


@router.post("/agents", response_model=AgentConfig, status_code=status.HTTP_201_CREATED)
async def create_agent(
    request: AgentCreateRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    service = AgentService(db)
    agent = await service.create_agent(request, current_user)
    return await service.agent_config_with_stats(agent)


# 3d: один handler, два маршрута. `/agent?agent_id=` — историческая форма SPA;
# `/agents/{agent_id}` — REST-вид; раньше был 405, т.к. совпадал только DELETE.
@router.get("/agent", response_model=AgentConfig)
@router.get("/agents/{agent_id}", response_model=AgentConfig)
async def get_agent(
    agent_id: str,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    service = AgentService(db)
    agent = await require_agent_admin(db, agent_id, current_user)
    return await service.agent_config_with_stats(agent)


@router.delete("/agents/{agent_id}")
async def deactivate_agent(
    agent_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AgentService(db).soft_delete_agent(agent_id, current_user)


@router.post("/agents/{agent_id}:restore", response_model=AgentConfig)
async def restore_agent(
    agent_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    service = AgentService(db)
    agent = await service.restore_agent(agent_id, current_user)
    return await service.agent_config_with_stats(agent)


@router.post("/agents/{agent_id}:pause", response_model=AgentConfig)
async def pause_agent(
    agent_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Пауза: чат стоп, настройки и привязка KB сохраняются."""
    service = AgentService(db)
    agent = await service.pause_agent(agent_id, current_user)
    return await service.agent_config_with_stats(agent)


@router.post("/agents/{agent_id}:resume", response_model=AgentConfig)
async def resume_agent(
    agent_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Снять паузу; удалённый — только через `:restore`."""
    service = AgentService(db)
    agent = await service.resume_agent(agent_id, current_user)
    return await service.agent_config_with_stats(agent)


@router.put("/agent", response_model=AgentConfig)
async def update_agent(
    agent_id: str,
    request: AgentUpdateRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    service = AgentService(db)
    agent = await service.update_agent(agent_id, request, current_user)
    return await service.agent_config_with_stats(agent)


@router.get("/agents/{agent_id}/members", response_model=AgentMemberListResponse)
async def list_agent_members(
    agent_id: str,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    members = await AgentService(db).list_members(agent_id, current_user)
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
    return await AgentService(db).create_member(agent_id, request, current_user)


@router.delete("/agents/{agent_id}/members/{admin_id}")
async def delete_agent_member(
    agent_id: str,
    admin_id: int,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AgentService(db).delete_member(agent_id, admin_id, current_user)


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
    return await AgentService(db).kb_status_payload(agent_id, current_user)


@router.get("/quota", response_model=QuotaInfo)
async def get_quota(
    agent_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Информация о квоте"""
    return await AgentService(db).get_quota_info(agent_id, current_user)


# ========== Эндпоинт агента по умолчанию ==========


@router.get("/agent:default", response_model=AgentConfig)
async def get_default_agent(
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    service = AgentService(db)
    agent = await service.get_default_agent(current_user)
    return service.agent_config(agent)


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

    agent = await AgentRepository(db).get_public_active(agent_id)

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
    agent = await AgentRepository(db).get_by_id(agent_id)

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

# ------------------------------------------------------------- procedures / fixed facts

def _procedure_payload(procedure: Procedure) -> ProcedurePayload:
    steps = procedure.steps if isinstance(procedure.steps, list) else []
    return ProcedurePayload(
        id=procedure.id,
        agent_id=procedure.agent_id,
        name=procedure.name,
        steps=[
            {
                "text": str(step.get("text", "")),
                "requires_action": step.get("requires_action"),
            }
            for step in steps
            if isinstance(step, dict) and str(step.get("text", "")).strip()
        ],
        enabled=bool(procedure.enabled),
        created_at=procedure.created_at,
        updated_at=procedure.updated_at,
    )


def _steps_to_json(steps) -> list[dict]:
    return [
        {"text": step.text, "requires_action": step.requires_action}
        for step in steps
    ]


@router.get("/agents/{agent_id}/procedures", response_model=ProcedureListResponse)
async def list_procedures(
    agent_id: str,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    await require_agent_admin(db, agent_id, current_user)
    procedures = await ProcedureRepository(db).list_for_agent(agent_id)
    items = [_procedure_payload(procedure) for procedure in procedures]
    return ProcedureListResponse(items=items, total=len(items))


@router.post(
    "/agents/{agent_id}/procedures",
    response_model=ProcedurePayload,
    status_code=status.HTTP_201_CREATED,
)
async def create_procedure(
    agent_id: str,
    payload: ProcedureCreateRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    await require_agent_admin(db, agent_id, current_user)
    procedure = Procedure(
        agent_id=agent_id,
        name=payload.name.strip(),
        steps=_steps_to_json(payload.steps),
        enabled=payload.enabled,
    )
    repo = ProcedureRepository(db)
    await repo.create(procedure)
    await db.commit()
    await repo.refresh(procedure)
    return _procedure_payload(procedure)


@router.put(
    "/agents/{agent_id}/procedures/{proc_id}", response_model=ProcedurePayload
)
async def update_procedure(
    agent_id: str,
    proc_id: str,
    payload: ProcedureUpdateRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    await require_agent_admin(db, agent_id, current_user)
    repo = ProcedureRepository(db)
    procedure = await repo.get_for_agent(agent_id, proc_id)
    if not procedure:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Procedure not found"
        )
    if payload.name is not None:
        procedure.name = payload.name.strip()
    if payload.steps is not None:
        procedure.steps = _steps_to_json(payload.steps)
    if payload.enabled is not None:
        procedure.enabled = payload.enabled
    await db.commit()
    await repo.refresh(procedure)
    return _procedure_payload(procedure)


@router.delete("/agents/{agent_id}/procedures/{proc_id}")
async def delete_procedure(
    agent_id: str,
    proc_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    await require_agent_admin(db, agent_id, current_user)
    repo = ProcedureRepository(db)
    procedure = await repo.get_for_agent(agent_id, proc_id)
    if not procedure:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Procedure not found"
        )
    await repo.delete(procedure)
    await db.commit()
    return {"deleted": True, "id": proc_id}


@router.put("/agents/{agent_id}/fixed-facts", response_model=FixedFactsResponse)
async def update_fixed_facts(
    agent_id: str,
    payload: FixedFactsRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Сохранить fixed facts оператора; промпт читает их на каждом сообщении."""
    agent = await require_agent_admin(db, agent_id, current_user)
    value = payload.fixed_facts
    agent.fixed_facts = value.strip() if isinstance(value, str) and value.strip() else None
    await db.commit()
    await db.refresh(agent)
    return FixedFactsResponse(fixed_facts=agent.fixed_facts)
