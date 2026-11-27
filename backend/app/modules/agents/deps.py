"""Хелперы доступа к агенту и сборки конфига — общие для agents и chat."""

from fastapi import (
    Depends,
    HTTPException,
    status,
    Request,
)
from fastapi.security import HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, distinct
from typing import Any, Dict, Optional
import logging
from datetime import datetime, timezone

import app.core.database as database
from app.core.database import get_db
from app.core.config import DEFAULT_AGENT_MAX_TOKENS, settings
from app.modules.agents.models import Agent, AgentMember
from app.modules.knowledge.models import URLSource, KnowledgeBase, KbDocument
from app.modules.chat.models import ChatSession
from app.modules.users.models import AdminUser
from app.api.schemas import (
    normalize_widget_origin,
)
from app.core.encryption import decrypt_api_key
from app.modules.knowledge.qa import QaService
from app.modules.chat.keyword_fallback import KeywordHit, match_for_kb
from app.modules.chat.business_hours import (
    away_message as business_hours_away_message,
    config_payload as business_hours_config_payload,
)
from app.modules.chat.answer_quality import (
    DEFAULT_RESTRICTED_REPLY,
)
from app.modules.chat.visitor_identity import (
    IDENTITY_MISMATCH,
    identity_required,
    verify_visitor_identity,
)
from app.modules.agents.prompt_templates import load_persona_prompt

TRANSCRIPT_SENT = "Transcript sent"
TRANSCRIPT_ALREADY_SENT = "Transcript was already sent"
TRANSCRIPT_NO_CONTACT_EMAIL = "This session has no contact email"

logger = logging.getLogger(__name__)

STREAM_FIRST_TOKEN_TIMEOUT_SECONDS = 15.0
STREAM_MAX_DURATION_SECONDS = 300.0

# Пресеты персон (только на бэкенде; фронт не видит текст целиком).
PERSONA_PRESETS = {
    "general": load_persona_prompt("general"),
    "customer-service": load_persona_prompt("customer-service"),
    "sales": load_persona_prompt("sales"),
}


def mask_api_key(api_key: Optional[str]) -> Optional[str]:
    if not api_key or len(api_key) < 8:
        return None
    return f"{api_key[:3]}***{api_key[-4:]}"


def get_restricted_reply(
    restricted_reply: Optional[str],
    default: str,
) -> str:
    return restricted_reply or default


def get_agent_plaintext_keys(agent: Agent) -> Optional[str]:
    """Расшифрованный API-ключ агента; для default — fallback из env."""
    stored_key = decrypt_api_key(agent.api_key)
    if stored_key:
        return stored_key
    # Запасной ключ из env для агента по умолчанию
    if agent.id == settings.default_agent_id:
        return settings.deepseek_api_key
    return None


def _non_empty_str(value: Any) -> Optional[str]:
    """Trim строки или None для пустого/не-строки — не `"   "`."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None

# #60 — два режима источника ответа. `off` — безопасный default при апгрейде:
# строка до колонки (или с legacy #44) сохраняет поведение байт в байт.
FALLBACK_MODE_OFF = "off"
FALLBACK_MODE_KEYWORD = "keyword"
FALLBACK_MODES = frozenset({FALLBACK_MODE_OFF, FALLBACK_MODE_KEYWORD})
# #60: маркер scripted-хода в `ChatResponse`, SSE `done` и строке ассистента. Текст, не ответ модели.
SCRIPTED_MODE = "scripted"
SCRIPTED_MATCHED_BY = "keyword"
# 3a: маркер отклонённого хода. Это НЕ ответ модели — mode должен дойти до клиента,
# а не default `ai`, иначе нельзя отличить «бот сказал» от «мы отказали».
RATE_LIMITED_MODE = "rate_limited"

def fallback_mode(agent: Any) -> str:
    """Читает `agent.fallback_mode`, неизвестное → `"off"`.

    Единый reader для всех решений в файле. NULL, пустая строка, legacy #44
    (`llm`, `llm_then_keyword`) и прочее → `off`; keyword-путь только явным действием оператора.
    """
    raw = getattr(agent, "fallback_mode", None)
    if not isinstance(raw, str):
        return FALLBACK_MODE_OFF
    normalised = raw.strip().lower()
    return normalised if normalised in FALLBACK_MODES else FALLBACK_MODE_OFF

def _wants_keyword_fallback(agent: Any) -> bool:
    """True, если `fallback_mode` разрешает ответ keyword-путём без LLM."""
    return fallback_mode(agent) == FALLBACK_MODE_KEYWORD

async def _scripted_answer(
    agent: Agent,
    message: str,
    db: Optional[AsyncSession] = None,
    *,
    force: bool = False,
) -> Optional[KeywordHit]:
    """Единственное место scripted (keyword FAQ) ответа (#60).

    Все эндпоинты и пять outage-сайтов — без расхождения «включён ли keyword» и «какую KB ищем».
    Только БД: без `get_llm_service`, `QaService.search`, `KbRetrievalService.retrieve`.

    Returns:
        ``None`` при промахе, нет KB или `fallback_mode` не opt-in. `hits` здесь не трогаем —
        см. `record_scripted_hit` после реальной выдачи.

    `force=True` — без проверки режима; только preview (#66), не из публичного API.
    """
    if not force and not _wants_keyword_fallback(agent):
        return None
    kb_id = getattr(agent, "kb_id", None)
    if not kb_id:
        return None
    if db is not None:
        return await match_for_kb(db, str(kb_id), message)
    # На failure-sites нет live-сессии (stream не держит conn, пока идёт провайдер):
    # короткая сессия, как у `QaService.search`, закрыть до return.
    async with database.AsyncSessionLocal() as short_db:
        return await match_for_kb(short_db, str(kb_id), message)

async def _build_scripted_turn(
    agent: Agent,
    message: str,
    db: Optional[AsyncSession] = None,
    *,
    force: bool = False,
) -> Dict[str, Any]:
    """Payload одного scripted-хода: ответ пары или промах.

    Промах тоже ответ (#60): `restricted_reply` с `qa_id = None`; `matched_by` только при hit.
    Только resolve; hit-счётчик — после commit на выдачу (до gate #19, иначе 400 раздует hits).
    """
    hit = await _scripted_answer(agent, message, db, force=force)
    if hit is not None:
        return {
            "qa_id": hit.qa_id,
            "reply": hit.answer,
            "score": hit.score,
            "matched": list(hit.matched),
            "matched_by": SCRIPTED_MATCHED_BY,
        }
    return {
        "qa_id": None,
        "reply": get_restricted_reply(
            getattr(agent, "restricted_reply", None), DEFAULT_RESTRICTED_REPLY
        ),
        "score": None,
        "matched": [],
        # Нет матча — источник не указываем. `mode` всё равно scripted: не от LLM.
        "matched_by": None,
    }

async def _failure_scripted_turn(
    agent: Optional[Agent],
    message: str,
    restricted_reply: Optional[str],
    default: str,
    db: Optional[AsyncSession] = None,
) -> Dict[str, Any]:
    """Ответ для одного из пяти сайтов сбоя провайдера (#60).

    Keyword-путь — до `restricted_reply`. При opt-in и матче — FAQ с `mode="scripted"`;
    иначе прежняя фраза (`default`/`restricted_reply`); промах scripted — тоже 200.
    Единый helper, чтобы пять сайтов не разъехались.

    `mode` = `scripted`, если ход обслужил keyword (hit или miss); `ai` без opt-in.
    См. `_scripted_answer` про отсутствие сессии БД на этом пути.
    """
    opted_in = agent is not None and _wants_keyword_fallback(agent)
    hit = await _scripted_answer(agent, message, db) if opted_in else None
    if hit is not None:
        await record_scripted_hit(hit.qa_id, db)
        return {
            "reply": hit.answer,
            "mode": SCRIPTED_MODE,
            "matched_by": SCRIPTED_MATCHED_BY,
            "matched": list(hit.matched),
            "score": hit.score,
        }
    return {
        "reply": get_restricted_reply(restricted_reply, default),
        "mode": SCRIPTED_MODE if opted_in else "ai",
        "matched_by": None,
        "matched": [],
        "score": None,
    }

async def record_scripted_hit(qa_id: Optional[str], db: Optional[AsyncSession] = None) -> None:
    """Учёт выданной пары через `QaService.record_hit`.

    Короткая сессия как в `_scripted_answer`; сбой счётчика не ломает ответ посетителю.
    """
    if not qa_id:
        return
    try:
        if db is not None:
            await QaService().record_hit(qa_id, db)
            return
        async with database.AsyncSessionLocal() as short_db:
            await QaService().record_hit(qa_id, short_db)
    except Exception as error:  # counting must never break the answer
        logger.warning("Обновление счётчика scripted Q&A пропущено для %s: %s", qa_id, error)

def build_agent_config(
    agent: Agent, *, kb_name: Optional[str] = None, kb_status: Optional[str] = None
) -> dict:
    """Сериализация агента; детали KB передаются снаружи, здесь не запрашиваются."""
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
        # #43 политика диалога: business-hours JSON и away copy round-trip в payload agent.
        "business_hours": business_hours_config_payload(agent),
        "away_message": business_hours_away_message(agent),
        # #41: disclosure (дословно, сервер не переводит) и prechat policy — round-trip для settings.
        "ai_disclosure": getattr(agent, "ai_disclosure", None),
        "prechat_mode": getattr(agent, "prechat_mode", None) or "off",
        # #60: третий источник ответа — тот же reader, что chat path; settings не
        # покажет значение, которое runtime не чтёт (NULL → `off`).
        "fallback_mode": fallback_mode(agent),
        # #47 webhooks: endpoint round-trip; signing secret write-only — в payload только флаг.
        "webhook_url": getattr(agent, "webhook_url", None),
        "webhook_secret_set": bool(
            decrypt_api_key(getattr(agent, "webhook_secret", None))
        ),
        # #46 подписанная identity: секрет write-only. `identity_secret_set` для settings —
        # host page должен передавать `identify({email, hash})`.
        "identity_secret_set": identity_required(agent),
        # #40: install surface round-trip для редактирования на settings.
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


def as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if not dt:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def build_agent_config_with_stats(agent: Agent, db: AsyncSession) -> dict:
    """Payload агента, живые счётчики, имя/статус привязанной KB.

    `file_count` — строки KbDocument KB агента.
    """
    kb_name = None
    kb_status = None
    if getattr(agent, "kb_id", None):
        kb_row = (
            await db.execute(
                select(KnowledgeBase.name, KnowledgeBase.status).where(
                    KnowledgeBase.id == agent.kb_id
                )
            )
        ).first()
        if kb_row:
            kb_name, kb_status = kb_row[0], str(kb_row[1])

    config = build_agent_config(agent, kb_name=kb_name, kb_status=kb_status)
    # `URLSource` в scope KB: url_count — число URL привязанной KB.
    url_count = 0
    if getattr(agent, "kb_id", None):
        url_count = (
            await db.scalar(
                select(func.count(URLSource.id)).where(
                    URLSource.kb_id == agent.kb_id
                )
            )
        ) or 0
    file_count = 0
    if getattr(agent, "kb_id", None):
        file_count = (
            await db.scalar(
                select(func.count(KbDocument.id)).where(
                    KbDocument.kb_id == agent.kb_id,
                    ~KbDocument.filename.like("url\\_%", escape="\\"),
                )
            )
        ) or 0
    active_session_count = await db.scalar(
        select(func.count(ChatSession.id)).where(
            ChatSession.agent_id == agent.id,
            ChatSession.status != "closed",
        )
    )
    # Distinct visitors, не сессии: null/пустой visitor_id — аноним, не считаем человеком.
    visitor_count = await db.scalar(
        select(func.count(distinct(ChatSession.visitor_id))).where(
            ChatSession.agent_id == agent.id,
            ChatSession.visitor_id.isnot(None),
            ChatSession.visitor_id != "",
        )
    )
    config.update(
        {
            "url_count": url_count,
            "file_count": file_count,
            "active_session_count": active_session_count or 0,
            "visitor_count": visitor_count or 0,
        }
    )
    return config


WIDGET_ORIGIN_NOT_ALLOWED_DETAIL = "Widget origin not allowed"
WIDGET_ORIGIN_NOT_ALLOWED_CODE = "ORIGIN_NOT_ALLOWED"
# #29: pause — отдельное состояние жизненного цикла, не soft delete; виджет отличает
# «временно выкл» от «удалён».
AGENT_PAUSED_DETAIL = "Agent is paused"
# #46: identity посетителя не сходится с HMAC agent. `detail` — машинный токен,
# SSE `code` — та же строка; виджет рисует фразу, а не голый 403.
IDENTITY_MISMATCH_DETAIL = IDENTITY_MISMATCH


def normalize_request_origin(value: str) -> Optional[str]:
    raw_value = value.strip()
    if not raw_value:
        return None

    try:
        return normalize_widget_origin(raw_value)
    except ValueError:
        return None


def get_request_origin(request: Request) -> Optional[str]:
    origin = normalize_request_origin(request.headers.get("Origin", ""))
    if origin:
        return origin

    referer = request.headers.get("Referer", "")
    return normalize_request_origin(referer)


def enforce_widget_origin_whitelist(
    agent: Agent,
    request: Request,
    admin_user: Optional[AdminUser] = None,
) -> None:
    # Whitelist origin обходят только admin / super_admin (тест из дашборда).
    # support и остальные на публичных chat endpoint проходят whitelist.
    if admin_user and admin_user.role in ("super_admin", "admin"):
        return

    configured_origins = agent.allowed_widget_origins or []
    if not configured_origins:
        return

    allowed_origins = {
        origin for origin in configured_origins if isinstance(origin, str) and origin
    }
    if not allowed_origins:
        return

    request_origin = get_request_origin(request)
    if request_origin in allowed_origins:
        return

    logger.warning(
        "Заблокирован widget-запрос с origin %r для агента %s. Разрешённые origins: %s",
        request_origin,
        agent.id,
        sorted(allowed_origins),
        extra={"event": "widget.origin.blocked", "agent_id": agent.id},
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=WIDGET_ORIGIN_NOT_ALLOWED_DETAIL,
    )


def enforce_signed_visitor_identity(agent: Agent, visitor_id: Optional[str]) -> None:
    """#46 — отклонить identity, не сходящуюся с HMAC agent.

    Публичный маршрут не сам chat-ход (`/chat/messages`, `/chat/escalate`,
    `/chat/release`) вызывает это до действия по visitor_id. Проверка владельца
    сессии — второй gate: здесь *кто* звонит, там — владелец ли сессии.

    Agent без `identity_secret` принимает всё — текущее поведение, embed не ломается.
    """
    # `verify_visitor_identity` даёт True без секрета (нечего проверять) — нужный
    # regression guard. Один вызов: `identity_required` сначала расшифровал бы дважды.
    if verify_visitor_identity(agent, visitor_id):
        return
    logger.warning(
        "Подписанная идентичность посетителя отклонена agent_id=%s",
        agent.id,
        extra={"event": "visitor.identity.rejected", "agent_id": agent.id},
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN, detail=IDENTITY_MISMATCH_DETAIL
    )


def require_bound_kb(agent: Agent) -> str:
    """Upload/URL/index требуют привязанной KB; авто-создания нет."""
    kb_id = getattr(agent, "kb_id", None)
    if not kb_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Agent has no knowledge base bound. Bind one first.",
        )
    return str(kb_id)

def ensure_agent_access(agent: Agent, current_user: AdminUser):
    if getattr(agent, "deleted_at", None):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Agent is deleted")
    if current_user.role == "super_admin":
        return
    if not any(
        member.admin_user_id == current_user.id
        for member in getattr(agent, "members", [])
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Agent access denied"
        )


async def require_agent_for_admin(
    db: AsyncSession,
    agent_id: str,
    current_user: AdminUser,
    include_deleted: bool = False,
    allowed_member_roles: tuple[str, ...] | None = None,
) -> Agent:
    """Загрузить агента и проверить доступ.

    Иерархия:
    - super_admin workspace: совпадение workspace_id, без fallback по членству
    - член агента: строка AgentMember с ролью из `allowed_member_roles`

    Args:
        allowed_member_roles: допустимые `AgentMember.role`; None — любая роль члена.
    """
    result = await db.execute(select(Agent).where(Agent.id == agent_id))
    agent = result.scalar_one_or_none()
    if not agent:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Agent {agent_id} not found"
        )
    if not include_deleted and getattr(agent, "deleted_at", None):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Agent is deleted")

    # super_admin workspace: совпадение workspace, без fallback по membership
    if current_user.role == "super_admin":
        if not current_user.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current admin has no workspace assigned",
            )
        if current_user.workspace_id != agent.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Agent not in your workspace",
            )
        return agent

    # Не super_admin: обязательно membership
    member_result = await db.execute(
        select(AgentMember).where(
            AgentMember.agent_id == agent.id,
            AgentMember.admin_user_id == current_user.id,
        )
    )
    member = member_result.scalar_one_or_none()
    if not member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Agent access denied"
        )

    # Проверка роли участника, если задан allowed_member_roles
    if allowed_member_roles is not None and member.role not in allowed_member_roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient role for this agent",
        )

    return agent


async def require_agent_admin(
    db: AsyncSession,
    agent_id: str,
    current_user: AdminUser,
    include_deleted: bool = False,
) -> Agent:
    """Требовать admin агента или super_admin workspace."""
    return await require_agent_for_admin(
        db, agent_id, current_user, include_deleted, allowed_member_roles=("admin",)
    )


async def require_agent_operator(
    db: AsyncSession,
    agent_id: str,
    current_user: AdminUser,
    include_deleted: bool = False,
) -> Agent:
    """Оператор (admin/support) или super_admin workspace."""
    return await require_agent_for_admin(
        db,
        agent_id,
        current_user,
        include_deleted,
        allowed_member_roles=("admin", "support"),
    )


async def require_workspace_super_for_agent(
    db: AsyncSession,
    agent_id: str,
    current_user: AdminUser,
    include_deleted: bool = False,
) -> Agent:
    """Super_admin workspace для lifecycle агента."""
    result = await db.execute(select(Agent).where(Agent.id == agent_id))
    agent = result.scalar_one_or_none()
    if not agent:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Agent {agent_id} not found"
        )
    if not include_deleted and getattr(agent, "deleted_at", None):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Agent is deleted")

    if current_user.role != "super_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only workspace super admin can manage agents",
        )
    if current_user.workspace_id != agent.workspace_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Agent not in your workspace"
        )

    return agent


# Аутентификация
security = HTTPBearer()

# Глобальный экземпляр сервиса
# ========== Внедрение зависимостей ==========


async def get_current_agent(
    agent_id: str,
    db: AsyncSession = Depends(get_db),
) -> Agent:
    """Текущий Agent"""
    result = await db.execute(select(Agent).where(Agent.id == agent_id))
    agent = result.scalar_one_or_none()

    if not agent or getattr(agent, "deleted_at", None):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Agent {agent_id} not found"
        )

    return agent


