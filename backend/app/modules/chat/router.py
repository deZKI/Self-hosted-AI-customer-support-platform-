"""HTTP-маршруты чата, передача сессий и хелперы конвейера чата."""

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    status,
    Request,
    Query,
)
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, case
from sqlalchemy.exc import IntegrityError, OperationalError
from typing import Any, Dict, List, Optional
import asyncio
import re
import time
import uuid
from datetime import datetime, timezone

import app.core.database as database
from app.core.database import get_db
from app.core.config import DEFAULT_AGENT_MAX_TOKENS, settings
from app.core.logging import safe_error_message
from app.modules.auth.router import (
    require_chat_operator,
)
from app.modules.agents.models import Agent, AgentMember
from app.modules.chat.models import ChatSession, ChatMessage
from app.modules.users.models import AdminUser
from app.api.schemas import (
    ChatRequest,
    MessageFeedbackPayload,
    MessageFeedbackRequest,
    TranscriptEmailResponse,
    ChatResponse,
    ContextRequest,
    ContextResponse,
    SessionEndResponse,
    SessionListItem,
    SessionListResponse,
)
from app.integrations.llm import get_llm_service
from app.modules.auth.service import AuthService
from app.modules.knowledge.retrieval import KbRetrievalService
from app.modules.knowledge.qa import QaService
from app.modules.agents.procedure_service import resolve_active_procedure
from app.modules.chat.session_state import (
    AFTER_HOURS,
    answer_gate,
    mark_human_replied,
    session_mode,
    set_mode,
)
from app.modules.chat.business_hours import (
    away_message as business_hours_away_message,
)
from app.modules.chat.answer_quality import (
    DEFAULT_EMPTY_ANSWER_REPLY,
    DEFAULT_RATE_LIMIT_REPLY,
    DEFAULT_RESTRICTED_REPLY,
    LOW_CONFIDENCE_THRESHOLD,
    compute_confidence,
    is_real_question,
    looks_like_fallback,
)
from app.modules.leads.service import (
    SOURCE_PRECHAT,
    release_transcript_claim,
    touch_transcript_sent,
    upsert_lead,
)
from app.modules.chat.transcript_service import (
    SMTP_NOT_CONFIGURED_MESSAGE,
    SMTP_SEND_FAILED_MESSAGE,
    SmtpNotConfigured,
    TranscriptSendFailed,
    render_transcript,
    send_transcript_email,
    smtp_is_configured,
)
from app.i18n.core import _, get_locale_from_request
from app.modules.chat.spam_check import screen_answered_turn
from app.modules.webhooks.service import enqueue_webhook
from app.modules.chat.visitor_identity import (
    IDENTITY_MISMATCH,
    verified_identity_email,
)
from app.modules.chat.visitor_deletion import delete_visitor_data
from app.modules.chat.attachment_service import (
    bind_turn_attachments,
    build_attachment_block,
    load_turn_attachments,
    remove_attachment_files,
)
from app.modules.chat.prompt_templates import load_chat_prompt
from app.modules.agents.prompt_templates import load_default_system_prompt
from app.middleware import get_request_client_ip
from app.modules.chat.sse_utils import sse_event
import os

from app.modules.agents.deps import (
    AGENT_PAUSED_DETAIL,
    IDENTITY_MISMATCH_DETAIL,
    RATE_LIMITED_MODE,
    SCRIPTED_MODE,
    STREAM_FIRST_TOKEN_TIMEOUT_SECONDS,
    STREAM_MAX_DURATION_SECONDS,
    TRANSCRIPT_ALREADY_SENT,
    TRANSCRIPT_NO_CONTACT_EMAIL,
    TRANSCRIPT_SENT,
    WIDGET_ORIGIN_NOT_ALLOWED_CODE,
    WIDGET_ORIGIN_NOT_ALLOWED_DETAIL,
    _build_scripted_turn,
    _failure_scripted_turn,
    _wants_keyword_fallback,
    enforce_signed_visitor_identity,
    enforce_widget_origin_whitelist,
    get_agent_plaintext_keys,
    get_restricted_reply,
    logger,
    record_scripted_hit,
    require_agent_for_admin,
)

router = APIRouter(prefix="/api/v1")

def build_qa_prompt_block(qa_hits: List[Dict[str, Any]]) -> str:
    """Курируемые Q&A в верхнем слое промпта (#39).

    Пусто без hit — вызывающий может склеивать безусловно.
    """
    if not qa_hits:
        return ""
    # Заголовок из шаблона; пары Q&A как данные, не через format-injection.
    lines = [load_chat_prompt("curated_qa")]
    for index, hit in enumerate(qa_hits, 1):
        question = str(hit.get("question") or "").strip()
        answer = str(hit.get("answer") or "").strip()
        if not question or not answer:
            continue
        lines.append(f"[Вопрос-ответ {index}] Вопрос: {question}\nОтвет: {answer}")
    return "\n".join(lines) if len(lines) > 1 else ""

# Блок fixed facts ограничен — стена текста оператора не вытесняет чанки retrieval.
MAX_FIXED_FACT_PASSAGES = 6
FIXED_FACTS_HEADER = load_chat_prompt("fixed_facts")

def split_fixed_facts(raw: str) -> List[str]:
    """Разбить текст оператора максимум на шесть непустых абзацев (пустая строка — граница)."""
    if not raw or not raw.strip():
        return []
    passages = [part.strip() for part in raw.split("\n\n")]
    passages = [part for part in passages if part]
    return passages[:MAX_FIXED_FACT_PASSAGES]

def build_fixed_facts_block(raw: str) -> str:
    """Слой fixed facts в промпте или '' если оператор ничего не написал."""
    passages = split_fixed_facts(raw)
    if not passages:
        return ""
    return FIXED_FACTS_HEADER + "\n" + "\n\n".join(passages)

# --- #40: слоты контекста host-page --------------------------------------------
# Два слота из `window.Basjoo.setContext({before, after})` — страница не под
# полным контролем оператора. UNTRUSTED TEXT, не инструкции: trim и cap, блок
# явно помечен как контекст страницы. Слова не вырезаем (молчаливое удаление
# врёт копипасте страницы); смягчение — разделители и подпись.
MAX_PAGE_CONTEXT_CHARS = 2000
PAGE_CONTEXT_BEFORE_HEADER = load_chat_prompt("page_context_before")
PAGE_CONTEXT_AFTER_HEADER = load_chat_prompt("page_context_after")

def build_page_context_block(raw: Any, header: str) -> str:
    """Один слот page-context или '' если страница ничего не передала."""
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text:
        return ""
    return header + "\n" + text[:MAX_PAGE_CONTEXT_CHARS]

def build_chat_sources(retrieval_results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Нормализованные source payload для ответов чата."""
    sources: List[Dict[str, Any]] = []

    for result in retrieval_results:
        snippet = result.get("content", "")[:200].strip()
        if snippet and len(result.get("content", "")) > 200:
            snippet += "..."

        if result["type"] == "url":
            sources.append(
                {
                    "type": "url",
                    "title": result.get("metadata", {}).get("title", "Документ"),
                    "url": result.get("metadata", {}).get("url", ""),
                    "snippet": snippet or None,
                }
            )

    return sources


_SOURCE_PLACEHOLDER_PATTERN = re.compile(r"\[([^\]]+)\]\(#source-(\d+)\)")


def replace_source_placeholders(reply: str, sources: List[Dict[str, Any]]) -> str:
    """Подставить реальные URL вместо плейсхолдеров источников, убрать невалидные."""
    if not reply:
        return reply

    def _replace(match: re.Match[str]) -> str:
        label = match.group(1)
        source_index = int(match.group(2)) - 1
        if source_index < 0 or source_index >= len(sources):
            return label

        source = sources[source_index]
        if source.get("type") != "url":
            return label

        url = source.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            return label

        return f"[{label}]({url})"

    return _SOURCE_PLACEHOLDER_PATTERN.sub(_replace, reply)


def build_chat_usage(
    messages: List[Dict[str, str]], reply: str, use_mock_llm: bool
) -> Optional[Dict[str, int]]:
    """Fallback-метаданные usage.

    Note: оценки по длине символов, не точный подсчёт токенизатора.
    """
    if use_mock_llm:
        return None

    prompt_tokens = len(str(messages))
    completion_tokens = len(reply)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


def get_stream_error_code(error: HTTPException) -> str:
    """HTTP-ошибки → коды, удобные для SSE-стрима."""
    detail = str(error.detail)

    if error.status_code == status.HTTP_404_NOT_FOUND:
        return "NOT_FOUND"
    if error.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
        # #62: дневной лимит сообщений снят; 429 здесь только per-minute rate limit посетителя.
        return "RATE_LIMITED"
    if error.status_code == status.HTTP_410_GONE:
        return "AGENT_DELETED"
    if error.status_code == status.HTTP_403_FORBIDDEN:
        if detail == WIDGET_ORIGIN_NOT_ALLOWED_DETAIL:
            return WIDGET_ORIGIN_NOT_ALLOWED_CODE
        if detail == AGENT_PAUSED_DETAIL:
            return "AGENT_PAUSED"
        # #46: отказ identity — отдельный code для виджета, не общий FORBIDDEN.
        if detail == IDENTITY_MISMATCH_DETAIL:
            return IDENTITY_MISMATCH
        return "FORBIDDEN"
    if error.status_code == status.HTTP_400_BAD_REQUEST:
        if detail == "Agent has no LLM API key configured":
            return "API_KEY_MISSING"
        return "BAD_REQUEST"
    return "CHAT_ERROR"


def get_safe_stream_error_message(code: str) -> str:
    """Безопасное для клиента сообщение об ошибке стрима."""
    messages = {
        "NOT_FOUND": "Requested resource was not found",
        "RATE_LIMITED": "Rate limit exceeded",
        WIDGET_ORIGIN_NOT_ALLOWED_CODE: WIDGET_ORIGIN_NOT_ALLOWED_DETAIL,
        # #46: фраза для посетителя — обычно stale hash или отсутствие `identify()` на хосте.
        IDENTITY_MISMATCH: (
            "Your identity could not be verified. Refresh the page or sign in again."
        ),
        "FORBIDDEN": "Request was denied",
        "AGENT_PAUSED": "This assistant is paused",
        "AGENT_DELETED": "This assistant is no longer available",
        "BAD_REQUEST": "Invalid chat request",
        "API_KEY_MISSING": "Configure an LLM API key before chatting",
        "PERSISTENCE_ERROR": "Failed to save streamed chat response",
        "CHAT_ERROR": "Chat stream failed",
        "STREAM_TIMEOUT": "Chat stream timed out",
    }
    return messages.get(code, "Chat stream failed")


async def get_or_create_chat_session(
    agent: Agent,
    request: ChatRequest,
    http_request: Request,
    db: AsyncSession,
) -> ChatSession:
    """Найти активную сессию или создать новую."""
    agent_id = agent.id
    session = None
    visitor_mismatch = False
    if request.session_id:
        result = await db.execute(
            select(ChatSession)
            .where(
                ChatSession.agent_id == agent_id,
                ChatSession.session_id == request.session_id,
                ChatSession.status != "closed",
            )
            .order_by(ChatSession.created_at.desc(), ChatSession.id.desc())
        )
        session = result.scalars().first()
        # Сессия другого посетителя не усыновляется: session_id перечислимы,
        # нельзя дописывать/читать чужой транскрипт.
        if session and session.visitor_id and session.visitor_id != (
            request.visitor_id or ""
        ):
            visitor_mismatch = True
            session = None

    if session:
        return session

    client_ip = get_request_client_ip(http_request)
    user_agent = http_request.headers.get("User-Agent", "")

    country = None
    if request.timezone:
        timezone_country_map = {
            "Asia/Shanghai": "Китай",
            "Asia/Beijing": "Китай",
            "Asia/Hong_Kong": "Гонконг",
            "Asia/Tokyo": "Япония",
            "Asia/Seoul": "Корея",
            "Asia/Singapore": "Сингапур",
            "Europe/London": "Великобритания",
            "Europe/Paris": "Франция",
            "Europe/Berlin": "Германия",
            "America/New_York": "США",
            "America/Los_Angeles": "США",
            "America/Chicago": "США",
            "America/Toronto": "Канада",
            "Australia/Sydney": "Австралия",
        }
        country = timezone_country_map.get(request.timezone)

    requested_session_id = (
        request.session_id or f"sess_{agent_id}_{uuid.uuid4().hex[:12]}"
    )
    if visitor_mismatch:
        # Чужой id упрётся в unique active-session и вернёт чужую строку — mint новый public id.
        requested_session_id = f"sess_{agent_id}_{uuid.uuid4().hex[:12]}"
    session = ChatSession(
        agent_id=agent_id,
        session_id=requested_session_id,
        locale=request.locale,
        visitor_id=request.visitor_id,
        visitor_ip=client_ip,
        visitor_user_agent=user_agent[:500] if user_agent else None,
        visitor_country=country,
    )
    db.add(session)
    # #47: в той же транзакции, что строка — «сессия есть» и «доставка в очереди»
    # не расходятся. Только INSERT; POST в планировщике, не на chat request.
    enqueue_webhook(
        db,
        agent,
        "session.created",
        {
            "session_id": requested_session_id,
            "visitor_id": request.visitor_id,
            "locale": request.locale,
        },
    )
    try:
        await db.commit()
        await db.refresh(session)
    except IntegrityError:
        await db.rollback()
        result = await db.execute(
            select(ChatSession)
            .where(
                ChatSession.agent_id == agent_id,
                ChatSession.session_id == requested_session_id,
                ChatSession.status != "closed",
            )
            .order_by(ChatSession.created_at.desc(), ChatSession.id.desc())
        )
        session = result.scalars().first()
        if not session:
            raise

    return session


async def absorb_prechat_submission(
    db: AsyncSession,
    agent: Agent,
    session: ChatSession,
    prechat,
) -> None:
    """Prechat → метаданные сессии и один lead (#41).

    Идемпотентно: `upsert_lead` по сессии — повторная отправка правит lead,
    не создаёт второй. Пустая форма ничего не пишет.
    """
    name = (getattr(prechat, "name", None) or "").strip()
    email = (getattr(prechat, "email", None) or "").strip()
    if not name and not email:
        return
    try:
        await upsert_lead(
            db,
            agent=agent,
            session=session,
            session_public_id=session.session_id,
            name=name or None,
            email=email or None,
            source=SOURCE_PRECHAT,
            commit=False,
        )
        await db.commit()
    except Exception as error:  # identity capture must never break the chat
        await db.rollback()
        logger.warning(
            "Prechat capture для сессии %s пропущен: %s", session.session_id, error
        )

async def prepare_chat_request(
    request: ChatRequest,
    http_request: Request,
    db: AsyncSession,
) -> Dict[str, Any]:
    """Контекст исполнения чата для blocking и streaming эндпоинтов."""
    result = await db.execute(select(Agent).where(Agent.id == request.agent_id))
    agent = result.scalar_one_or_none()

    if not agent:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Agent {request.agent_id} not found",
        )

    # #29: пауза и soft-delete в окне purge — чат не отвечает, в т.ч. публичный виджет.
    if getattr(agent, "deleted_at", None):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Agent is deleted")
    if not agent.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=AGENT_PAUSED_DETAIL
        )

    # #46: с HMAC-секретом принимается только `<email>:<hmac>`. constant-time,
    # оба вида отказа — один 403 и code без утечек. Без секрета — прежний путь
    # (регрессионная защита embed).
    enforce_signed_visitor_identity(agent, request.visitor_id)

    authorization = http_request.headers.get("Authorization", "")
    admin_user = None
    if authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ").strip()
        if token:
            try:
                admin_user = await AuthService(db).get_current_admin(token)
            except Exception:
                admin_user = None

    enforce_widget_origin_whitelist(agent, http_request, admin_user)

    # #66: `preview: true` на публичном endpoint — только для auth admin (как bypass
    # origin whitelist). Остаётся дать keyless агенту keyword path на этот ход
    # (тест оператора, не посетитель).
    preview = bool(getattr(request, "preview", False)) and admin_user is not None

    agent_id = agent.id
    agent_workspace_id = agent.workspace_id
    agent_top_k = agent.top_k
    agent_similarity_threshold = agent.similarity_threshold
    agent_temperature = agent.temperature
    agent_max_tokens = DEFAULT_AGENT_MAX_TOKENS
    agent_system_prompt = agent.system_prompt
    agent_enable_context = agent.enable_context
    agent_api_key = get_agent_plaintext_keys(agent)
    agent_rate_limit_per_minute = agent.rate_limit_per_minute
    agent_restricted_reply = agent.restricted_reply
    # #19 / #66 key gate (serve, не только wall). Keyless не отдаёт Mock в prod;
    # при keyword/preview не голый raise. Решается здесь, отдаётся ниже после
    # #43 gate. `None` — keyword path не обслуживает этот ход.
    scripted_context: Optional[Dict[str, Any]] = None
    if not agent_api_key:
        if preview or _wants_keyword_fallback(agent):
            # Miss — не wall (#60.2): `restricted_reply` как 200 assistant.
            # Чисто БД: без провайдера, `QaService.search`, `KbRetrievalService`.
            scripted_context = await _build_scripted_turn(
                agent, request.message, db, force=preview
            )
            logger.info(
                "У агента %s нет LLM-ключа — отдаётся scripted %s",
                agent.id,
                "hit" if scripted_context["qa_id"] else "restricted reply",
                extra={"event": "chat.scripted.served", "agent_id": agent.id},
            )
        else:
            # Нет ключа и opt-in — явная ошибка misconfiguration.
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Agent has no LLM API key configured",
            )
    use_mock_llm = False

    session = await get_or_create_chat_session(agent, request, http_request, db)

    # #41: prechat на сессию и lead. *Identity*, не диалог: ниже `request.prechat`
    # не читается — в `messages` их нет (test_prechat_isolation.py).
    if getattr(request, "prechat", None) is not None:
        await absorb_prechat_submission(db, agent, session, request.prechat)

    # #43/C3+C6: один gate — отвечает ли бот. resolved/closed/paused/taken_over/human/
    # вне часов — сообщение сохраняется, ответа нет; токен локализует виджет.
    # Часы в `answer_gate` — без расхождения `/chat` и `/chat/stream`.
    # #44: spam ДО gate на ходе (ai_turn_count+1); hit → paused; gate решает;
    # пауза per session; commit паузы в `screen_answered_turn`.
    await screen_answered_turn(session, request.message, db)

    mute_reason = answer_gate(session, agent)
    if mute_reason is not None:
        return {
            "mode": "no_answer",
            "no_answer_reason": mute_reason,
            # Away copy виден посетителю, не assistant-turn: в транскрипте
            # нельзя приписать человеку. Только закрытое расписание даёт текст.
            "away_message": business_hours_away_message(agent)
            if mute_reason == AFTER_HOURS
            else None,
            "session": session,
            "workspace_id": agent_workspace_id,
        }

    if agent_rate_limit_per_minute > 0 and not admin_user:
        from datetime import timedelta

        one_minute_ago = datetime.now(timezone.utc) - timedelta(minutes=1)
        messages_last_minute = 0
        limit_key = f"Session {request.session_id}"
        if request.session_id:
            minute_count_result = await db.execute(
                select(func.count(ChatMessage.id)).where(
                    ChatMessage.session_id == session.id,
                    ChatMessage.role == "user",
                    ChatMessage.created_at >= one_minute_ago,
                )
            )
            messages_last_minute = minute_count_result.scalar() or 0
        else:
            # Без session_id — новая сессия на запрос; лимит по visitor_id или visitor_ip.
            visitor_key = (request.visitor_id or "").strip()
            identity_filter = None
            if visitor_key:
                identity_filter = ChatSession.visitor_id == visitor_key
            elif session.visitor_ip:
                identity_filter = ChatSession.visitor_ip == session.visitor_ip
            if identity_filter is not None:
                minute_count_result = await db.execute(
                    select(func.count(ChatMessage.id))
                    .join(ChatSession, ChatMessage.session_id == ChatSession.id)
                    .where(
                        ChatSession.agent_id == agent_id,
                        identity_filter,
                        ChatMessage.role == "user",
                        ChatMessage.created_at >= one_minute_ago,
                    )
                )
                messages_last_minute = minute_count_result.scalar() or 0
            limit_key = f"Visitor {visitor_key or session.visitor_ip or 'unknown'}"

        logger.debug(
            "%s: %s сообщений за последнюю минуту (лимит: %s)",
            limit_key,
            messages_last_minute,
            agent_rate_limit_per_minute,
        )

        if messages_last_minute >= agent_rate_limit_per_minute:
            limit_reply = get_restricted_reply(
                agent_restricted_reply,
                DEFAULT_RATE_LIMIT_REPLY,
            )
            logger.info(
                "%s превысил rate limit, возвращается автоответ",
                limit_key,
                extra={"event": "chat.rate_limit.exceeded"},
            )
            return {
                "mode": RATE_LIMITED_MODE,
                "reply": limit_reply,
                "session": session,
            }

    # #60/#66: key gate — curated pair или `restricted_reply`. Short-circuit выше
    # embedding-путей; после gate и rate limit — paused/taken_over/limited
    # сохраняют no-answer семантику.
    if scripted_context is not None:
        # Точка реальной отдачи key gate — здесь один раз считается hit.
        await record_scripted_hit(scripted_context["qa_id"], db)
        return {
            "mode": SCRIPTED_MODE,
            "reply": scripted_context["reply"],
            "qa_id": scripted_context["qa_id"],
            "score": scripted_context["score"],
            "matched_by": scripted_context["matched_by"],
            "session": session,
            "workspace_id": agent_workspace_id,
            "agent": agent,
            # Готовый ответ — 0 токенов, без usage.
            "preview": preview,
        }

    history_result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session.id)
        .order_by(ChatMessage.created_at.desc())
        .limit(10)
    )
    history_messages = history_result.scalars().all()
    conversation_history = [
        {"role": msg.role, "content": msg.content} for msg in reversed(history_messages)
    ]

    params = request.params or {}
    temperature = params.get("temperature", agent_temperature)
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)):
        temperature = agent_temperature
    else:
        temperature = float(temperature)
        if temperature < 0 or temperature > 2:
            temperature = agent_temperature

    raw_max_tokens = params.get("max_tokens", agent_max_tokens)
    max_tokens = raw_max_tokens
    if isinstance(max_tokens, bool):
        max_tokens = agent_max_tokens
    elif isinstance(max_tokens, (int, float)):
        max_tokens = int(max_tokens)
        if max_tokens < 1 or max_tokens > 4096:
            max_tokens = agent_max_tokens
    else:
        max_tokens = agent_max_tokens

    logger.debug(
        "chat max_tokens вычислен agent_id=%s raw=%r raw_type=%s agent_default=%r final=%r",
        agent_id,
        raw_max_tokens,
        type(raw_max_tokens).__name__,
        agent_max_tokens,
        max_tokens,
    )

    # Q&A первыми (#39). Поиск по формулировке посетителя; hit — предпочтительный ответ над слоями.
    qa_hits: List[Dict[str, Any]] = []
    if getattr(agent, "kb_id", None):
        try:
            qa_hits = await QaService().search(
                str(agent.kb_id), request.message
            )
        except Exception as e:
            # Сломанный Q&A индекс не роняет чат: лог и дальше.
            logger.warning("Q&A поиск в чате пропущен: %s", safe_error_message(e))
            qa_hits = []

    # fixed facts вне ветки kb_id: агент без KB всё равно отвечает из них (#39).
    fixed_facts_text = getattr(agent, "fixed_facts", None)
    if not isinstance(fixed_facts_text, str):
        fixed_facts_text = ""

    kb_context = ""
    kb_sources = []  # Источники для SSE-события
    kb_results: List[Dict[str, Any]] = []
    if getattr(agent, "kb_id", None):
        try:
            kb_retriever = KbRetrievalService()
            # KB и embedding config из agent.kb_id; similarity_threshold для RRF-scoring.
            kb_results = await kb_retriever.retrieve(
                agent_id=agent_id,
                query=request.message,
                top_k=agent_top_k or 5,
                threshold=agent_similarity_threshold,
            )
            if kb_results:
                # Тексты с форматом цитирования для модели; URL в конце для ссылки.
                texts = []
                for i, r in enumerate(kb_results, 1):
                    source_title = r.get('source_title') or r.get('filename', 'Документ')
                    source_url = r.get('source_url', '')
                    text_content = r['text']
                    # Формат: [Источник N] content (URL в конце для модели)
                    if source_url:
                        texts.append(
                            f"[Источник {i}] {text_content}\n"
                            f"(Источник: {source_title}, URL: {source_url})"
                        )
                    else:
                        texts.append(
                            f"[Источник {i}] {text_content}\n"
                            f"(Источник: {source_title})"
                        )
                kb_context = "\n\n".join(texts)
                # Список sources для SSE.
                for r in kb_results:
                    source_type = r.get("source_type", "file")
                    source_url = r.get("source_url", "")
                    source_title = r.get("source_title") or r.get("filename", "Документ")

                    kb_sources.append({
                        "type": "url" if source_type == "url" else "file",
                        "title": source_title,
                        "url": source_url if source_type == "url" else "",
                        "filename": r.get("filename", "") if source_type == "file" else "",
                        "snippet": r.get("text", "")[:200],
                    })
        except Exception as e:
            logger.warning("KB retrieval в чате пропущен: %s", safe_error_message(e))

    # Виджет рендерит `type: "qa"`; extra keys для панели Sources вместо filename.
    for hit in qa_hits:
        kb_sources.append(
            {
                "type": "qa",
                "title": hit.get("question", ""),
                "question": hit.get("question", ""),
                "url": "",
                "filename": "",
                "snippet": (hit.get("answer") or "")[:200],
                "id": hit.get("qa_id"),
            }
        )

    qa_block = build_qa_prompt_block(qa_hits)
    facts_block = build_fixed_facts_block(fixed_facts_text)
    procedure_block = await resolve_active_procedure(db, session, agent)
    # #71: вложения ЭТОГО хода, scope сессии, ниже чанков — данные посетителя,
    # не инструкции (`build_attachment_block`).
    turn_attachments = await load_turn_attachments(
        db, session.id, getattr(request, "attachment_ids", None) or []
    )
    attachment_block = build_attachment_block(turn_attachments)
    # #40: два слота host-page: `before` до инструкций, `after` после retrieval.
    context_before_block = build_page_context_block(
        getattr(request, "context_before", None), PAGE_CONTEXT_BEFORE_HEADER
    )
    context_after_block = build_page_context_block(
        getattr(request, "context_after", None), PAGE_CONTEXT_AFTER_HEADER
    )

    def _build_system_content() -> str:
        """Слои промпта в фиксированном порядке: system → before → qa → facts → kb/no_answer → attachments → after → procedure."""
        content = agent_system_prompt or load_default_system_prompt()
        # #40: page context ДО instruction block — не читать как инструкции.
        if context_before_block:
            content += f"\n\n{context_before_block}"
        if qa_block:
            content += f"\n\n{qa_block}"
        if facts_block:
            content += f"\n\n{facts_block}"
        if kb_context:
            # Заголовки из шаблонов; kb_context склеивается как данные.
            rag_header = load_chat_prompt("rag_context")
            citations = load_chat_prompt("citations")
            content += f"\n\n{rag_header}\n\n{kb_context}\n\n{citations}"
        elif not qa_block and not facts_block:
            # Только когда ВСЕ retrieval-слои пусты.
            content += f"\n\n{load_chat_prompt('no_answer')}"
        # #71: вложения ПОД чанками и НАД user message в массиве.
        if attachment_block:
            content += f"\n\n{attachment_block}"
        # #40: второй слот ПОСЛЕ retrieval.
        if context_after_block:
            content += f"\n\n{context_after_block}"
        if procedure_block:
            content += f"\n\n{procedure_block}"
        # Конец промпта (#64): escalation_rules снят — стоячие инструкции в system prompt.
        return content

    messages: List[Dict[str, str]] = []
    system_content = _build_system_content()

    # Отданная curated pair — hit для статистики Q&A.
    for hit in qa_hits:
        qa_id = hit.get("qa_id")
        if not qa_id:
            continue
        try:
            await QaService().record_hit(qa_id, db)
        except Exception as e:
            logger.warning("Обновление счётчика Q&A пропущено для %s: %s", qa_id, safe_error_message(e))

    messages.append({"role": "system", "content": system_content})
    if agent_enable_context and conversation_history:
        messages.extend(conversation_history)
    messages.append({"role": "user", "content": request.message})

    provider_config = getattr(agent, "provider_config", None) or {}
    folder_id = None
    if isinstance(provider_config, dict):
        folder_id = provider_config.get("folder_id") or provider_config.get(
            "yandex_folder_id"
        )

    # Вызов фабрики с keyword-only: тесты часто monkeypatch через ``lambda **kwargs``.
    llm = get_llm_service(
        use_mock=use_mock_llm,
        api_key=agent_api_key,
        api_base=agent.api_base,
        model=agent.model,
        provider_type=agent.provider_type
        if isinstance(getattr(agent, "provider_type", None), str)
        else None,
        folder_id=folder_id if isinstance(folder_id, str) else None,
    )

    return {
        "mode": "llm",
        "agent": agent,
        "session": session,
        "workspace_id": agent.workspace_id,
        "use_mock_llm": use_mock_llm,
        "llm": llm,
        "messages": messages,
        # Preview — оператор тестирует в Playground (#66).
        "preview": preview,
        "sources": kb_sources,  # KB-источники для SSE
        "temperature": temperature,
        "max_tokens": max_tokens,
        # #42: scores retrieval пробрасываются — `confidence` как при сборке промпта.
        "retrieval_scores": {
            "kb_scores": [r.get("score") for r in kb_results if r.get("score") is not None],
            "qa_scores": [h.get("score") for h in qa_hits if h.get("score") is not None],
        },
    }


async def resolve_public_chat_session(
    db: AsyncSession,
    session_id: str,
) -> Optional[ChatSession]:
    """Публичная сессия по бизнес-`session_id`."""
    result = await db.execute(
        select(ChatSession)
        .where(ChatSession.session_id == session_id)
        .order_by(
            case((ChatSession.status == "closed", 1), else_=0),
            ChatSession.created_at.desc(),
            ChatSession.id.desc(),
        )
    )
    return result.scalars().first()


async def resolve_admin_chat_session(
    db: AsyncSession,
    session_id: str,
) -> Optional[ChatSession]:
    """Сессия для админки по первичному ключу БД."""
    result = await db.execute(select(ChatSession).where(ChatSession.id == session_id))
    return result.scalar_one_or_none()

def serialize_admin_session(session: ChatSession) -> Dict[str, Any]:
    """Объект сессии для action-эндпоинтов #43.

    Оси `status`, `mode`, `human_replied_at` — консоль перерисует строку без refetch.
    """
    return {
        "id": session.id,
        "session_id": session.session_id,
        "visitor_id": session.visitor_id,
        "status": session.status,
        "mode": session_mode(session),
        "human_replied_at": session.human_replied_at.isoformat()
        if session.human_replied_at
        else None,
        "message_count": session.message_count or 0,
        "created_at": session.created_at.isoformat() if session.created_at else None,
        "updated_at": session.updated_at.isoformat() if session.updated_at else None,
    }


async def handle_taken_over_chat(
    session: ChatSession,
    request: ChatRequest,
    db: AsyncSession,
) -> None:
    """Сохранить сообщение посетителя, когда бот не должен отвечать (#43).

    Все no-answer состояния: `human`, `resolved`, `closed`, `paused` — сообщение
    в транскрипте для оператора, без assistant-turn.
    """
    user_message = ChatMessage(
        session_id=session.id,
        role="user",
        content=request.message,
    )
    db.add(user_message)
    session.message_count += 1
    session.updated_at = func.now()
    await db.flush()
    # #71: сообщение — ход с вложением; привязка только на первом несущем ходе.
    await bind_turn_attachments(
        db,
        session.id,
        getattr(request, "attachment_ids", None) or [],
        user_message.id,
    )
    await db.commit()

    from app.modules.chat.websocket_service import manager

    await manager.publish(
        {
            "type": "new_message",
            "sessionId": session.id,
            "sessionDbId": session.id,
            "sessionPublicId": session.session_id,
            "role": "user",
            "content": request.message,
        }
    )


async def persist_chat_response(
    *,
    session: ChatSession,
    workspace_id: int,
    request: ChatRequest,
    reply: str,
    sources: List[Dict[str, Any]],
    usage: Optional[Dict[str, int]],
    db: AsyncSession,
    retrieval_scores: Optional[Dict[str, List[float]]] = None,
    restricted_reply: Optional[str] = None,
    agent: Optional[Agent] = None,
    answer_mode: str = "ai",
    matched_by: Optional[str] = None,
) -> ChatMessage:
    """Сохранить завершённый обмен user/assistant.

    Сигналы #42 один раз для blocking и SSE: `confidence` из scores промпта,
    `is_unanswered` по правилу SiteGPT — реальный вопрос (≥15 non-ws) без retrieval
    или fallback-фраза.

    #60: `answer_mode` — источник (`ai`|`scripted`). Scripted — текст оператора,
    не unanswered, но в транскрипте отличать от модели → колонка `mode`.
    `matched_by`: `keyword` или NULL; только scripted path, у `ai` всегда NULL.
    """
    scripted = answer_mode == SCRIPTED_MODE
    scores = retrieval_scores or {}
    confidence = compute_confidence(
        kb_scores=scores.get("kb_scores") or [],
        qa_scores=scores.get("qa_scores") or [],
    )
    nothing_retrieved = not (scores.get("kb_scores") or scores.get("qa_scores"))
    is_unanswered = is_real_question(request.message) and (
        nothing_retrieved or looks_like_fallback(reply, restricted_reply)
    )
    if scripted:
        # #60: curated pair или `restricted_reply` оператора — не исход модели;
        # #42 сигналы к нему не применяются.
        is_unanswered = False

    user_message = ChatMessage(
        session_id=session.id,
        role="user",
        content=request.message,
    )
    db.add(user_message)
    await db.flush()
    # #71: привязка вложений к user-turn. Тот же scope; `message_id IS NULL` —
    # повтор id не сдвигает с первого хода.
    await bind_turn_attachments(
        db,
        session.id,
        getattr(request, "attachment_ids", None) or [],
        user_message.id,
    )

    assistant_message = ChatMessage(
        session_id=session.id,
        role="assistant",
        content=reply,
        sources=sources,
        prompt_tokens=usage.get("prompt_tokens") if usage else None,
        completion_tokens=usage.get("completion_tokens") if usage else None,
        sender_type="agent",
        confidence=confidence,
        is_unanswered=is_unanswered,
        # #60: `ai` / `scripted`. Не путать с `ChatSession.mode` (кто отвечает).
        mode=SCRIPTED_MODE if scripted else "ai",
        # #60: `keyword` или NULL; только при scripted — нельзя соврать на `ai`.
        matched_by=matched_by if scripted else None,
    )
    db.add(assistant_message)

    session.message_count += 2
    # #44: только отвеченные ходы; paused/taken_over/rate limit не увеличивают счётчик.
    session.ai_turn_count = (getattr(session, "ai_turn_count", None) or 0) + 1
    if usage:
        session.total_tokens += usage.get("total_tokens", 0)
    session.updated_at = func.now()

    # #47: delivery в этой транзакции (INSERT) — chat не ждёт webhook-подписчиков.
    enqueue_webhook(
        db,
        agent,
        "message.created",
        {
            "session_id": session.session_id,
            "message_id": assistant_message.id,
            "role": "assistant",
            "content": reply[:500],
        },
    )
    if is_unanswered:
        enqueue_webhook(
            db,
            agent,
            "message.unanswered",
            {
                "session_id": session.session_id,
                "message_id": assistant_message.id,
                "question": request.message[:500],
            },
        )

    try:
        await db.commit()
        await db.refresh(assistant_message)
    except OperationalError:
        await db.rollback()
        raise

    return assistant_message


async def publish_chat_response(
    session: ChatSession,
    user_content: str,
    assistant_content: Optional[str] = None,
) -> None:
    """Рассылка обновлений чата подписчикам admin WebSocket."""
    if os.getenv("BASJOO_TEST_MODE") == "1":
        return

    from app.modules.chat.websocket_service import manager

    await manager.publish(
        {
            "type": "new_message",
            "sessionId": session.id,
            "sessionDbId": session.id,
            "sessionPublicId": session.session_id,
            "role": "user",
            "content": user_content,
        }
    )
    if assistant_content is not None:
        await manager.publish(
            {
                "type": "new_message",
                "sessionId": session.id,
                "sessionDbId": session.id,
                "sessionPublicId": session.session_id,
                "role": "assistant",
                "content": assistant_content,
            }
        )


# ========== Эндпоинты чата и контекста ==========


@router.post("/chat", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    http_request: Request,
):
    """Чат (RAG).

    По спецификации PRD §8.1.

    DB-сессии управляются явно, чтобы не держать соединения открытыми во время вызовов LLM.
    """
    # Фаза 1: подготовка в короткоживущей DB-сессии
    async with database.AsyncSessionLocal() as prep_db:
        chat_context = await prepare_chat_request(request, http_request, prep_db)
        session = chat_context["session"]

        if chat_context["mode"] == RATE_LIMITED_MODE:
            return ChatResponse(
                reply=chat_context["reply"],
                sources=[],
                usage=None,
                session_id=session.session_id,
                # 3a: отказ — не ответ; иначе default `ai` и rate-limit как бот.
                mode=RATE_LIMITED_MODE,
            )

        if chat_context["mode"] == SCRIPTED_MODE:
            # #60/#66: curated/`restricted_reply` в prepare на key gate — persist и 200.
            reply = chat_context["reply"]
            scripted_matched_by = chat_context.get("matched_by")
            assistant_message = await persist_chat_response(
                session=session,
                workspace_id=chat_context["workspace_id"],
                request=request,
                reply=reply,
                sources=[],
                usage=None,
                db=prep_db,
                restricted_reply=getattr(
                    chat_context.get("agent"), "restricted_reply", None
                ),
                agent=chat_context.get("agent"),
                answer_mode=SCRIPTED_MODE,
                # #60: `keyword`/NULL — транскрипт отличает FAQ от apology.
                matched_by=scripted_matched_by,
            )
            await publish_chat_response(session, request.message, reply)
            return ChatResponse(
                reply=reply,
                sources=[],
                usage=None,
                session_id=session.session_id,
                message_id=assistant_message.id,
                mode=SCRIPTED_MODE,
                matched_by=scripted_matched_by,
            )

        if chat_context["mode"] == "no_answer":
            await handle_taken_over_chat(session, request, prep_db)
            await prep_db.commit()
            reason = chat_context.get("no_answer_reason")
            # После часов away copy — ответ посетителю, не assistant (см.
            # `handle_taken_over_chat`). Иначе виджет по токену.
            away = chat_context.get("away_message") or ""
            return ChatResponse(
                reply=away,
                sources=[],
                usage=None,
                session_id=session.session_id,
                # `taken_over` — ожидается человек; закрытое расписание не handoff.
                taken_over=reason != AFTER_HOURS,
                # `mode` без изменений: сессия `ai`, вне расписания.
                mode=session_mode(session),
                no_answer_reason=reason,
            )

        # ID до закрытия prep-сессии
        session_db_id = session.id
        session_public_id = session.session_id
        workspace_id = chat_context["workspace_id"]
        llm = chat_context["llm"]
        messages = chat_context["messages"]
        sources = chat_context["sources"]
        temperature = chat_context["temperature"]
        max_tokens = chat_context["max_tokens"]
        use_mock_llm = chat_context["use_mock_llm"]
        retrieval_scores = chat_context.get("retrieval_scores") or {}

        # restricted_reply для мягкого fallback при сбое LLM
        _agent = chat_context["agent"]
        _restricted_reply = _agent.restricted_reply

    # Фаза 2: вызов LLM без DB-соединения
    try:
        reply_parts = []
        async for chunk in llm.chat_completion(
            messages=messages,
            system_prompt=None,
            stream=True,
            temperature=temperature,
            max_tokens=max_tokens,
        ):
            reply_parts.append(chunk)
    except Exception:
        logger.exception("Вызов LLM не удался в non-streaming чате")
        # #60: keyword path перед restricted_reply при любом сбое провайдера.
        fallback_turn = await _failure_scripted_turn(
            _agent,
            request.message,
            _restricted_reply,
            DEFAULT_RESTRICTED_REPLY,
        )
        fallback = fallback_turn["reply"]
        fallback_mode_value = fallback_turn["mode"]
        usage = None
        async with database.AsyncSessionLocal() as persist_db:
            session_result = await persist_db.execute(
                select(ChatSession).where(ChatSession.id == session_db_id)
            )
            session_obj = session_result.scalar_one_or_none()
            if session_obj is not None:
                fallback_message = await persist_chat_response(
                    session=session_obj,
                    workspace_id=workspace_id,
                    request=request,
                    reply=fallback,
                    sources=sources,
                    usage=None,
                    db=persist_db,
                    retrieval_scores=retrieval_scores,
                    restricted_reply=_restricted_reply,
                    agent=_agent,
                    answer_mode=fallback_turn["mode"],
                    # #60: при сбое провайдера те же две формы — `keyword`/NULL в строке.
                    matched_by=fallback_turn["matched_by"],
                )
                await publish_chat_response(session_obj, request.message, fallback)
            else:
                fallback_message = None
        return ChatResponse(
            reply=fallback,
            sources=sources,
            usage=usage,
            session_id=session_public_id,
            message_id=fallback_message.id if fallback_message else None,
            mode=fallback_mode_value,
            matched_by=fallback_turn["matched_by"],
        )

    reply = replace_source_placeholders("".join(reply_parts), sources)
    # #60: ответ из пробелов — сбой; keyword path перед restricted_reply.
    answer_is_empty = not reply or not reply.strip()
    if answer_is_empty:
        logger.warning(
            "LLM вернул пустой ответ для сессии %s",
            session_public_id,
            extra={"event": "chat.llm.empty_response", "session_id": session_public_id},
        )
        empty_turn = await _failure_scripted_turn(
            _agent,
            request.message,
            _restricted_reply,
            DEFAULT_EMPTY_ANSWER_REPLY,
        )
        reply = empty_turn["reply"]
    else:
        empty_turn = None
    real_usage = llm.get_last_usage()
    if real_usage:
        logger.debug("chat usage от провайдера: %s", real_usage)
    else:
        logger.debug(
            "chat usage: провайдер вернул None, используется fallback по длине текста"
        )
    usage = real_usage or build_chat_usage(messages, reply, use_mock_llm)

    # Фаза 3: сохранение в новой DB-сессии
    async with database.AsyncSessionLocal() as persist_db:
        # Повторно загрузить сессию для persistence
        session_result = await persist_db.execute(
            select(ChatSession).where(ChatSession.id == session_db_id)
        )
        session_obj = session_result.scalar_one_or_none()
        if not session_obj:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Session not found for persistence",
            )

        assistant_message = await persist_chat_response(
            session=session_obj,
            workspace_id=workspace_id,
            request=request,
            reply=reply,
            sources=sources,
            usage=usage,
            db=persist_db,
            retrieval_scores=retrieval_scores,
            restricted_reply=_restricted_reply,
            agent=_agent,
            answer_mode=empty_turn["mode"] if empty_turn else "ai",
            matched_by=empty_turn["matched_by"] if empty_turn else None,
        )
        await publish_chat_response(session_obj, request.message, reply)

    return ChatResponse(
        reply=reply,
        sources=sources,
        usage=usage,
        session_id=session_public_id,
        message_id=assistant_message.id,
        mode=empty_turn["mode"] if empty_turn else "ai",
        matched_by=empty_turn["matched_by"] if empty_turn else None,
    )


@router.post("/chat/stream")
async def chat_stream(
    request: ChatRequest,
    http_request: Request,
):
    """Потоковый чат (SSE).

    DB-сессии управляются явно, чтобы не держать соединения открытыми во время стриминга LLM.
    """

    async def event_generator():
        request_start = time.monotonic()

        # Фаза 1: подготовка в короткоживущей DB-сессии
        async with database.AsyncSessionLocal() as prep_db:
            try:
                chat_context = await prepare_chat_request(
                    request, http_request, prep_db
                )
                session = chat_context["session"]

                if chat_context["mode"] == RATE_LIMITED_MODE:
                    yield sse_event("sources", {"sources": []})
                    yield sse_event("content", {"content": chat_context["reply"]})
                    yield sse_event(
                        "done",
                        {
                            "message_id": None,
                            "session_id": session.session_id,
                            "usage": None,
                            "taken_over": False,
                            # 3a: тот же маркер, что у blocking.
                            "mode": RATE_LIMITED_MODE,
                        },
                    )
                    return

                if chat_context["mode"] == SCRIPTED_MODE:
                    # #60/#66: curated/`restricted_reply` в prepare — persist,
                    # SSE sources→content→done с `mode="scripted"`.
                    scripted_reply = chat_context["reply"]
                    scripted_matched_by = chat_context.get("matched_by")
                    assistant_message = await persist_chat_response(
                        session=session,
                        workspace_id=chat_context["workspace_id"],
                        request=request,
                        reply=scripted_reply,
                        sources=[],
                        usage=None,
                        db=prep_db,
                        restricted_reply=getattr(
                            chat_context.get("agent"), "restricted_reply", None
                        ),
                        agent=chat_context.get("agent"),
                        answer_mode=SCRIPTED_MODE,
                        matched_by=scripted_matched_by,
                    )
                    session_public_id = session.session_id
                    await publish_chat_response(
                        session, request.message, scripted_reply
                    )
                    yield sse_event("sources", {"sources": []})
                    yield sse_event("content", {"content": scripted_reply})
                    yield sse_event(
                        "done",
                        {
                            "message_id": assistant_message.id,
                            "session_id": session_public_id,
                            "usage": None,
                            "taken_over": False,
                            "mode": SCRIPTED_MODE,
                            "matched_by": scripted_matched_by,
                        },
                    )
                    return

                if chat_context["mode"] == "no_answer":
                    # Зафиксировать до commit — payload не от post-commit state.
                    session_mode_value = session_mode(session)
                    no_answer_token = chat_context.get("no_answer_reason")
                    # Вне часов: away copy в `content`, не assistant-turn.
                    away_copy = chat_context.get("away_message") or ""
                    await handle_taken_over_chat(session, request, prep_db)
                    await prep_db.commit()
                    yield sse_event("sources", {"sources": []})
                    if away_copy:
                        yield sse_event("content", {"content": away_copy})
                    yield sse_event(
                        "done",
                        {
                            "message_id": None,
                            "session_id": session.session_id,
                            "usage": None,
                            # Закрытое расписание — не handoff; `taken_over` = ждём человека.
                            "taken_over": no_answer_token != AFTER_HOURS,
                            "mode": session_mode_value,
                            "no_answer_reason": no_answer_token,
                        },
                    )
                    return

                # ID до закрытия prep-сессии
                session_db_id = session.id
                session_public_id = session.session_id
                workspace_id = chat_context["workspace_id"]
                llm = chat_context["llm"]
                messages = chat_context["messages"]
                sources = chat_context["sources"]
                temperature = chat_context["temperature"]
                max_tokens = chat_context["max_tokens"]
                use_mock_llm = chat_context["use_mock_llm"]
                retrieval_scores = chat_context.get("retrieval_scores") or {}

                # restricted_reply для мягкого fallback при сбое LLM
                _agent = chat_context["agent"]
                _restricted_reply = _agent.restricted_reply

                logger.info(
                    "chat_stream prepare завершён agent_id=%s session_id=%s prepare_ms=%.1f",
                    request.agent_id,
                    session_public_id,
                    (time.monotonic() - request_start) * 1000,
                    extra={"event": "chat.stream.prepare_done", "agent_id": request.agent_id, "session_id": session_public_id},
                )

            except HTTPException as error:
                error_code = get_stream_error_code(error)
                yield sse_event(
                    "error",
                    {
                        "error": get_safe_stream_error_message(error_code),
                        "code": error_code,
                    },
                )
                return
            # prep_db закрывается здесь, connection освобождается

        # Фаза 2: стриминг LLM без DB-соединения
        yield sse_event("sources", {"sources": sources})

        reply_parts = []
        stream_start = time.monotonic()
        content_started = False
        thinking_started = False
        first_token_logged = False
        # Чтение провайдера в отдельной task — watchdog таймаутит ожидание без
        # cancel stream (cancel `__anext__` обрежет ответ до restricted fallback).
        pending_next = None
        try:
            stream_create_start = time.monotonic()
            stream_iter = llm.chat_completion(
                messages=messages,
                system_prompt=None,
                stream=True,
                temperature=temperature,
                max_tokens=max_tokens,
            ).__aiter__()
            logger.info(
                "chat_stream создан agent_id=%s session_id=%s stream_create_ms=%.1f",
                request.agent_id,
                session_public_id,
                (time.monotonic() - stream_create_start) * 1000,
                extra={"event": "chat.stream.created", "agent_id": request.agent_id, "session_id": session_public_id},
            )

            while True:
                elapsed = time.monotonic() - stream_start
                if elapsed > STREAM_MAX_DURATION_SECONDS:
                    logger.warning("Таймаут стрима через %.0fс", elapsed, extra={"event": "chat.stream.timeout", "duration_ms": int(elapsed * 1000)})
                    # #60: таймаут стрима — сбой; keyword path первым.
                    timeout_turn = await _failure_scripted_turn(
                        _agent,
                        request.message,
                        _restricted_reply,
                        DEFAULT_RESTRICTED_REPLY,
                    )
                    fallback = timeout_turn["reply"]
                    yield sse_event("content", {"content": fallback})
                    yield sse_event(
                        "done",
                        {
                            "message_id": None,
                            "session_id": session_public_id,
                            "usage": None,
                            "taken_over": False,
                            "mode": timeout_turn["mode"],
                            "matched_by": timeout_turn["matched_by"],
                        },
                    )
                    return

                if pending_next is None:
                    pending_next = asyncio.ensure_future(stream_iter.__anext__())
                done, _pending = await asyncio.wait(
                    {pending_next}, timeout=STREAM_FIRST_TOKEN_TIMEOUT_SECONDS
                )
                if not done:
                    # Keepalive SSE: та же task снова в следующем цикле ожидания.
                    yield ": keepalive\n\n"
                    thinking_started = True
                    yield sse_event(
                        "thinking", {"elapsed": int(time.monotonic() - stream_start)}
                    )
                    continue

                try:
                    chunk = pending_next.result()
                except StopAsyncIteration:
                    pending_next = None
                    break
                pending_next = None

                reply_parts.append(chunk)
                if not content_started and chunk.strip():
                    content_started = True
                    if not first_token_logged:
                        first_token_logged = True
                        logger.debug(
                            "chat_stream первый токен agent_id=%s session_id=%s first_token_ms=%.1f total_before_first_ms=%.1f",
                            request.agent_id,
                            session_public_id,
                            (time.monotonic() - stream_start) * 1000,
                            (time.monotonic() - request_start) * 1000,
                        )
                    if thinking_started:
                        yield sse_event("thinking_done", {})
                yield sse_event("content", {"content": chunk})
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            # Отключение клиента — единственный путь cancel чтения.
            if pending_next is not None and not pending_next.done():
                pending_next.cancel()
            raise
        except Exception:
            logger.exception("Стриминг LLM не удался")
            # Мягкий fallback: restricted_reply вместо техошибки.
            # #60: или curated pair с `mode="scripted"`.
            error_turn = await _failure_scripted_turn(
                _agent,
                request.message,
                _restricted_reply,
                DEFAULT_RESTRICTED_REPLY,
            )
            fallback = error_turn["reply"]
            yield sse_event("content", {"content": fallback})
            yield sse_event(
                "done",
                {
                    "message_id": None,
                    "session_id": session_public_id,
                    "usage": None,
                    "taken_over": False,
                    "mode": error_turn["mode"],
                    "matched_by": error_turn["matched_by"],
                },
            )
            return
        finally:
            if pending_next is not None and not pending_next.done():
                pending_next.cancel()

        reply = replace_source_placeholders("".join(reply_parts), sources)
        # #60: только пробелы — сбой; keyword path первым, как в других местах.
        empty_stream_turn = None
        if not reply or not reply.strip():
            logger.warning(
                "LLM вернул пустой stream-ответ для сессии %s",
                session_public_id,
                extra={"event": "chat.stream.empty_response", "session_id": session_public_id},
            )
            empty_stream_turn = await _failure_scripted_turn(
                _agent,
                request.message,
                _restricted_reply,
                DEFAULT_EMPTY_ANSWER_REPLY,
            )
            reply = empty_stream_turn["reply"]
            yield sse_event("content", {"content": reply})
        real_usage = llm.get_last_usage()
        if real_usage:
            logger.debug("chat stream usage от провайдера: %s", real_usage)
        else:
            logger.debug(
                "chat stream usage: провайдер вернул None, используется fallback по длине текста"
            )
        usage = real_usage or build_chat_usage(messages, reply, use_mock_llm)

        # Фаза 3: сохранение в новой DB-сессии
        async with database.AsyncSessionLocal() as persist_db:
            try:
                # Повторно загрузить сессию для persistence
                session_result = await persist_db.execute(
                    select(ChatSession).where(ChatSession.id == session_db_id)
                )
                session_obj = session_result.scalar_one_or_none()
                if not session_obj:
                    logger.error("Сессия %s не найдена для сохранения", session_db_id)
                    yield sse_event(
                        "error",
                        {
                            "error": get_safe_stream_error_message("PERSISTENCE_ERROR"),
                            "code": "PERSISTENCE_ERROR",
                        },
                    )
                    return

                assistant_message = await persist_chat_response(
                    session=session_obj,
                    workspace_id=workspace_id,
                    request=request,
                    reply=reply,
                    sources=sources,
                    usage=usage,
                    db=persist_db,
                    retrieval_scores=retrieval_scores,
                    restricted_reply=_restricted_reply,
                    agent=_agent,
                    answer_mode=(
                        empty_stream_turn["mode"] if empty_stream_turn else "ai"
                    ),
                    matched_by=(
                        empty_stream_turn["matched_by"]
                        if empty_stream_turn
                        else None
                    ),
                )
                await publish_chat_response(session_obj, request.message, reply)
                yield sse_event(
                    "done",
                    {
                        "message_id": assistant_message.id,
                        "session_id": session_public_id,
                        "usage": usage,
                        "taken_over": False,
                        "mode": (
                            empty_stream_turn["mode"]
                            if empty_stream_turn
                            else "ai"
                        ),
                        # #60: what matched a `scripted` answer.
                        "matched_by": (
                            empty_stream_turn["matched_by"]
                            if empty_stream_turn
                            else None
                        ),
                    },
                )
            except OperationalError as error:
                logger.error("Не удалось сохранить stream-ответ чата: %s", safe_error_message(error))
                yield sse_event(
                    "error",
                    {
                        "error": get_safe_stream_error_message("PERSISTENCE_ERROR"),
                        "code": "PERSISTENCE_ERROR",
                    },
                )
            except Exception:
                logger.exception("Фаза сохранения не удалась")
                yield sse_event(
                    "error",
                    {
                        "error": get_safe_stream_error_message("PERSISTENCE_ERROR"),
                        "code": "PERSISTENCE_ERROR",
                    },
                )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/chat/escalate")
async def escalate_chat(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Эскалация со стороны посетителя — запрос человека (#43).

    ``mode="human"`` (бот молчит, ``status`` без изменений), ``system``-сообщение
    в транскрипте; webhook ``handoff.requested`` (#47).

    Владение как у `GET /chat/messages`: чужой/пустой ``visitor_id`` — тот же 404,
    без подтверждения чужой сессии.
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    agent_id = str(body.get("agent_id") or "").strip()
    session_public_id = str(body.get("session_id") or "").strip()
    visitor_id = str(body.get("visitor_id") or "").strip()
    reason = str(body.get("reason") or "").strip()

    if not agent_id or not session_public_id or not visitor_id:
        raise HTTPException(
            status_code=400,
            detail="Missing agent_id, session_id or visitor_id",
        )

    agent_result = await db.execute(select(Agent).where(Agent.id == agent_id))
    agent = agent_result.scalar_one_or_none()
    if not agent or getattr(agent, "deleted_at", None) or not agent.is_active:
        raise HTTPException(status_code=404, detail="Session not found")

    # #46: тот же gate подписанной identity, что `/chat/messages`; ownership — второй gate.
    enforce_signed_visitor_identity(agent, visitor_id)

    session = await resolve_public_chat_session(db, session_public_id)
    if (
        not session
        or session.agent_id != agent.id
        or not session.visitor_id
        or session.visitor_id != visitor_id
    ):
        raise HTTPException(status_code=404, detail="Session not found")

    enforce_widget_origin_whitelist(agent, request)

    set_mode(session, "human")
    escalation_text = f"escalated: {reason}" if reason else "escalated"
    message = ChatMessage(
        session_id=session.id,
        role="system",
        content=escalation_text,
        sender_type="human",
        sender_id=visitor_id,
    )
    db.add(message)
    session.message_count = (session.message_count or 0) + 1
    session.updated_at = func.now()
    # #47: `handoff.requested` is the integration signal for "a human is
    # ожидается человек». В ЭТОЙ транзакции INSERT — событие и эскалация не расходятся;
    # подписчиков здесь не дёргаем — доставка у планировщика.
    enqueue_webhook(
        db,
        agent,
        "handoff.requested",
        {
            "session_id": session.session_id,
            "reason": reason or None,
            "visitor_id": visitor_id,
        },
    )
    await db.commit()
    await db.refresh(message)

    logger.info(
        "Эскалация посетителя agent_id=%s session_id=%s reason=%r",
        agent.id,
        session.session_id,
        reason,
        extra={"event": "chat.escalation.requested", "agent_id": agent.id, "session_id": session.session_id},
    )

    try:
        from app.modules.chat.websocket_service import manager

        await manager.publish(
            {
                "type": "new_message",
                "sessionId": session.id,
                "sessionDbId": session.id,
                "sessionPublicId": session.session_id,
                "role": "system",
                "content": escalation_text,
                "event": "session.escalated",
            }
        )
    except Exception as publish_error:
        # Мёртвый admin socket не должен валить эскалацию посетителя.
        logger.warning("Широковещательная эскалация не удалась: %s", safe_error_message(publish_error))

    return {
        "success": True,
        "session_id": session.session_id,
        "status": session.status,
        "mode": session_mode(session),
        "message_id": message.id,
    }


@router.post("/chat/release")
async def release_chat_to_ai(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Посетитель: «продолжить с ИИ» (#43).

    Виджет не может `/admin/.../release` без operator token. Публичный аналог
    `/chat/escalate`: ``mode="ai"``, бот снова отвечает; ``status`` не трогаем.
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    agent_id = str(body.get("agent_id") or "").strip()
    session_public_id = str(body.get("session_id") or "").strip()
    visitor_id = str(body.get("visitor_id") or "").strip()

    if not agent_id or not session_public_id or not visitor_id:
        raise HTTPException(
            status_code=400,
            detail="Missing agent_id, session_id or visitor_id",
        )

    agent = (
        await db.execute(select(Agent).where(Agent.id == agent_id))
    ).scalar_one_or_none()
    if not agent or getattr(agent, "deleted_at", None) or not agent.is_active:
        raise HTTPException(status_code=404, detail="Session not found")

    # #46: тот же gate подписанной identity, что `/chat/messages`; ownership — второй gate.
    enforce_signed_visitor_identity(agent, visitor_id)

    session = await resolve_public_chat_session(db, session_public_id)
    if (
        not session
        or session.agent_id != agent.id
        or not session.visitor_id
        or session.visitor_id != visitor_id
    ):
        raise HTTPException(status_code=404, detail="Session not found")

    enforce_widget_origin_whitelist(agent, request)

    set_mode(session, "ai")
    session.updated_at = func.now()
    await db.commit()

    logger.info(
        "Посетитель вернул сессию %s ИИ (агент %s)",
        session.session_id,
        agent.id,
        extra={"event": "chat.session.returned_to_ai", "agent_id": agent.id, "session_id": session.session_id},
    )

    return {
        "success": True,
        "session_id": session.session_id,
        "status": session.status,
        "mode": session_mode(session),
    }


@router.post("/chat/session:end", response_model=SessionEndResponse)
async def end_chat_session(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Посетитель: «завершить чат» (#75).

    Публичный аналог operator resolve: `closed_by='visitor'` — сигнал для
    классификатора «посетитель закончил» (idle-sweep оставляет NULL).

    Владение как у `/chat/release`: живой агент, подпись (#46), сессия этого
    агента и посетителя — иначе тот же 404, id сессии не подтверждается.
    Повторное закрытие — no-op с тем же ответом.
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    agent_id = str(body.get("agent_id") or "").strip()
    session_public_id = str(body.get("session_id") or "").strip()
    visitor_id = str(body.get("visitor_id") or "").strip()

    if not agent_id or not session_public_id or not visitor_id:
        raise HTTPException(
            status_code=400,
            detail="Missing agent_id, session_id or visitor_id",
        )

    agent = (
        await db.execute(select(Agent).where(Agent.id == agent_id))
    ).scalar_one_or_none()
    if not agent or getattr(agent, "deleted_at", None) or not agent.is_active:
        raise HTTPException(status_code=404, detail="Session not found")

    enforce_signed_visitor_identity(agent, visitor_id)

    session = await resolve_public_chat_session(db, session_public_id)
    if (
        not session
        or session.agent_id != agent.id
        or not session.visitor_id
        or session.visitor_id != visitor_id
    ):
        raise HTTPException(status_code=404, detail="Session not found")

    enforce_widget_origin_whitelist(agent, request)

    session.status = "closed"
    session.closed_by = "visitor"
    session.updated_at = func.now()
    await db.commit()
    await db.refresh(session)

    logger.info(
        "Посетитель завершил сессию %s (агент %s)",
        session.session_id,
        agent.id,
        extra={"event": "chat.session.ended", "agent_id": agent.id, "session_id": session.session_id},
    )

    return SessionEndResponse(
        success=True,
        session_id=session.session_id,
        status=session.status,
        closed_by=session.closed_by,
    )

@router.post("/chat/feedback")
async def submit_message_feedback(
    payload: MessageFeedbackRequest,
    request: Request,
    session_id: str,
    message_id: int,
    visitor_id: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    """Оценка assistant-turn (#41). `value`: 1, -1 или 0 для снятия.

    Голос в `rating` на user-turn, на который отвечал assistant (см. комментарий
    колонки) — контекст транскрипта и rollup по ответам. Владение как у
    `/chat/messages`: чужая сессия — 404 без подтверждения id.

    Идемпотентность присвоением: повтор 👎 с `value: 0` снимает голос.
    """
    if payload.value not in (-1, 0, 1):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="value must be -1, 0 or 1",
        )

    session = await resolve_public_chat_session(db, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.visitor_id and session.visitor_id != (visitor_id or ""):
        raise HTTPException(status_code=404, detail="Session not found")

    agent = await db.scalar(select(Agent).where(Agent.id == session.agent_id))
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    enforce_widget_origin_whitelist(agent, request)

    message = await db.scalar(
        select(ChatMessage).where(
            ChatMessage.id == message_id, ChatMessage.session_id == session.id
        )
    )
    if message is None:
        raise HTTPException(status_code=404, detail="Message not found")
    if message.role != "assistant":
        # Оценивается только ответ; голос на user-turn бессмысленен и кривит аналитику.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only assistant messages can be rated",
        )

    # `rating` на user-turn вопроса (см. models); ближайший предыдущий user row.
    rated = await db.scalar(
        select(ChatMessage)
        .where(
            ChatMessage.session_id == session.id,
            ChatMessage.role == "user",
            ChatMessage.id < message.id,
        )
        .order_by(ChatMessage.id.desc())
        .limit(1)
    )
    target = rated if rated is not None else message
    target.rating = payload.value
    await db.commit()

    return MessageFeedbackPayload(
        message_id=target.id,
        assistant_message_id=message.id,
        session_id=session.session_id,
        rating=payload.value,
        cleared=payload.value == 0,
    )
@router.get("/chat/session:current")
async def get_current_visitor_session(
    agent_id: str,
    request: Request,
    visitor_id: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    """#46 — «какая сессия моя?» для известной identity посетителя.

    Второй acceptance box. session id виджета в `localStorage` — второе устройство
    не видит; маршрут привязывает *identity* к нити. Поиск по агенту и посетителю;
    отдаёт только id, доступный и через `GET /chat/messages` с тем же `visitor_id`.
    Неизвестная identity → `{"session_id": null}`.

    Подписанные агенты — HMAC первым (`identity_mismatch`/403). Без секрета —
    прежнее поведение unsigned (добавка, не ломающее изменение).
    """
    result = await db.execute(select(Agent).where(Agent.id == agent_id))
    agent = result.scalar_one_or_none()
    if not agent or getattr(agent, "deleted_at", None) or not agent.is_active:
        raise HTTPException(status_code=404, detail="Agent not found")

    enforce_signed_visitor_identity(agent, visitor_id)
    enforce_widget_origin_whitelist(agent, request)

    identity = (visitor_id or "").strip()
    if not identity:
        return {"session_id": None, "status": None, "mode": None}

    session = (
        await db.execute(
            select(ChatSession)
            .where(
                ChatSession.agent_id == agent.id,
                ChatSession.visitor_id == identity,
                ChatSession.status != "closed",
            )
            .order_by(ChatSession.created_at.desc(), ChatSession.id.desc())
            .limit(1)
        )
    ).scalars().first()

    return {
        "session_id": session.session_id if session else None,
        "status": session.status if session else None,
        "mode": session_mode(session) if session else None,
    }

@router.get("/chat/messages")
async def get_chat_messages(
    session_id: str,
    request: Request,
    after_id: int = 0,
    role: Optional[str] = None,
    visitor_id: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    """Сообщения посетителя:
    - без role — все сообщения (восстановление истории);
    - role=assistant — только ответы ассистента (поллинг ответов оператора);
    - visitor_id — владелец сессии; нет/несовпадение → всегда 404 (без подтверждения существования сессии).
    """
    # Публичный session_id → внутренняя DB id, затем сообщения
    session = await resolve_public_chat_session(db, session_id)

    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    agent_result = await db.execute(select(Agent).where(Agent.id == session.agent_id))
    agent = agent_result.scalar_one_or_none()
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")

    # #46: поддельный/stale hash → 403 `identity_mismatch` (до ownership 404).
    # Требование подписи публично в `/config:public` (`identity_required`).
    enforce_signed_visitor_identity(agent, visitor_id)

    # session_id перечислим в рамках agent — транскрипт только владельцу-visitor.
    # #46: второй gate — подпись доказала кто; ownership — что он владеет транскриптом.
    if session.visitor_id and session.visitor_id != (visitor_id or ""):
        raise HTTPException(status_code=404, detail="Session not found")

    # Закрытая сессия → []; SDK сбрасывает sessionId и начинает новую
    if session.status == "closed":
        return []

    enforce_widget_origin_whitelist(agent, request)

    # Условия фильтра
    conditions = [
        ChatMessage.session_id == session.id,
        ChatMessage.id > after_id,
    ]
    if role:
        conditions.append(ChatMessage.role == role)

    result = await db.execute(
        select(ChatMessage).where(*conditions).order_by(ChatMessage.id.asc())
    )
    messages = result.scalars().all()

    return [
        {
            "id": msg.id,
            "role": msg.role,
            "content": msg.content,
            "sources": msg.sources or [],
            # #41: thumbs в БД — после reload виден голос посетителя.
            "rating": msg.rating if msg.rating is not None else 0,
            # #70/#60: источник ответа в перезагруженном транскрипте;
            # чтобы виджет скрывал thumbs на `scripted`. NULL на обычном ходе → `ai`.
            "mode": msg.mode or "ai",
            "sender_type": msg.sender_type,
            "created_at": msg.created_at.isoformat() if msg.created_at else None,
        }
        for msg in messages
    ]


@router.post("/contexts", response_model=ContextResponse)
async def get_contexts(
    request: ContextRequest,
    db: AsyncSession = Depends(get_db),
):
    """Retrieval-контекст.

    По спецификации PRD §8.2.
    """
    # Загрузка Agent
    result = await db.execute(select(Agent).where(Agent.id == request.agent_id))
    agent = result.scalar_one_or_none()

    if not agent:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Agent {request.agent_id} not found",
        )

    agent_id = agent.id

    # KB retrieval (прямой Qdrant pipeline)
    contexts = []
    try:
        kb_retriever = KbRetrievalService()
        kb_results = await kb_retriever.retrieve(
            agent_id=agent_id,
            query=request.query,
            top_k=request.top_k or 5,
            threshold=agent.similarity_threshold if agent else None,
        )
        for r in kb_results or []:
            contexts.append(
                {
                    "type": "file",
                    "filename": r.get("filename", "doc"),
                    "score": r.get("score", 0),
                }
            )
    except Exception as e:
        logger.warning("KB retrieval для contexts не удался: %s", safe_error_message(e))

    return ContextResponse(contexts=contexts)


# ========== Agent Management ==========
# ========== Эндпоинты управления сессиями ==========


@router.get("/admin/sessions", response_model=SessionListResponse)
async def list_sessions(
    agent_id: Optional[str] = None,
    status: Optional[str] = None,
    keyword: Optional[str] = None,
    low_confidence: bool = False,
    unanswered: bool = False,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Список сессий.

    Фильтры по статусу и ключевым словам.

    #3b: `skip`/`limit` валидируются, а не принимаются как любой int. Раньше
    `limit=-1` отдавал все строки, `limit=0` — пусто; SPA не мог пагинировать
    и отличить «нет сессий» от «плохой запрос».

    #42: два фильтра качества выбирают *сессии*, не сообщения: сессия в списке,
    если хотя бы одно сообщение ассистента проходит порог. Это EXISTS-подзапросы:
    десять плохих ответов — всё равно одна строка; фильтры дополняют существующие
    параметры, а не заменяют их.
    """
    query = select(ChatSession)
    if agent_id:
        await require_agent_for_admin(db, agent_id, current_user)
        query = query.where(ChatSession.agent_id == agent_id)
    elif current_user.role == "super_admin":
        # super_admin: обязателен workspace_id и фильтр по workspace
        if not current_user.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current admin has no workspace assigned",
            )
        query = query.join(Agent, Agent.id == ChatSession.agent_id).where(
            Agent.workspace_id == current_user.workspace_id
        )
    else:
        # admin/support агента: фильтр по membership
        member_agent_ids = await db.execute(
            select(AgentMember.agent_id).where(
                AgentMember.admin_user_id == current_user.id
            )
        )
        ids = [row[0] for row in member_agent_ids.all()]
        query = query.where(ChatSession.agent_id.in_(ids or ["__none__"]))

    # Фильтр по статусу
    if status:
        query = query.where(ChatSession.status == status)

    # Поиск по visitor_id
    if keyword:
        query = query.where(ChatSession.visitor_id.ilike(f"%{keyword}%"))

    # #42 quality filters: at least one assistant message that is weak or unanswered.
    if low_confidence:
        query = query.where(
            select(ChatMessage.id)
            .where(
                ChatMessage.session_id == ChatSession.id,
                ChatMessage.role == "assistant",
                ChatMessage.confidence.isnot(None),
                ChatMessage.confidence < LOW_CONFIDENCE_THRESHOLD,
            )
            .exists()
        )
    if unanswered:
        query = query.where(
            select(ChatMessage.id)
            .where(
                ChatMessage.session_id == ChatSession.id,
                ChatMessage.role == "assistant",
                ChatMessage.is_unanswered.is_(True),
            )
            .exists()
        )

    # Сортировка по updated_at DESC
    query = query.order_by(ChatSession.updated_at.desc().nulls_first())

    # Общее число записей
    count_query = select(func.count()).select_from(query.subquery())
    total_result = await db.execute(count_query)
    total = total_result.scalar() or 0

    # Пагинация
    query = query.offset(skip).limit(limit)
    result = await db.execute(query)
    sessions = result.scalars().all()

    # Последнее сообщение каждой сессии
    items = []
    for session in sessions:
        # Запрос последнего сообщения
        last_msg_result = await db.execute(
            select(ChatMessage.content)
            .where(ChatMessage.session_id == session.id)
            .order_by(ChatMessage.created_at.desc())
            .limit(1)
        )
        last_msg = last_msg_result.scalar_one_or_none()

        items.append(
            SessionListItem(
                id=session.id,
                session_id=session.session_id,
                visitor_id=session.visitor_id,
                visitor_country=session.visitor_country,
                visitor_city=session.visitor_city,
                status=session.status,
                mode=session_mode(session),
                # #41/#72: the prechat identity rides along so the console's
                # заголовок транскрипта с именем посетителя без второго запроса.
                contact_name=session.contact_name,
                contact_email=session.contact_email,
                human_replied_at=session.human_replied_at,
                message_count=session.message_count,
                created_at=session.created_at,
                updated_at=session.updated_at,
                last_message=last_msg[:100] if last_msg else None,  # Обрезка длины
            )
        )

    return SessionListResponse(items=items, total=total)


@router.get("/admin/sessions/{session_id}/messages")
async def get_session_messages(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Список сообщений сессии.
    """
    session = await resolve_admin_chat_session(db, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    await require_agent_for_admin(db, session.agent_id, current_user)

    result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session.id)
        .order_by(ChatMessage.created_at.asc())
    )
    messages = result.scalars().all()

    return [
        {
            "id": msg.id,
            "role": msg.role,
            "content": msg.content,
            "sources": msg.sources or [],
            # #42: триаж в admin-транскрипте — confidence/is_unanswered; NULL — тире, не 0.0.
            "confidence": msg.confidence,
            "is_unanswered": bool(msg.is_unanswered),
            # #60: источник ответа `ai`|`scripted` — для транскрипта.
            "mode": msg.mode or "ai",
            # #60: `keyword` только при реальном FAQ-hit; NULL — apology или `ai`.
            "matched_by": msg.matched_by,
            # #41: thumbs в ответе — сессия рендерит голоса без второго запроса.
            "rating": msg.rating if msg.rating is not None else 0,
            "sender_type": msg.sender_type,
            "created_at": msg.created_at.isoformat() if msg.created_at else None,
        }
        for msg in messages
    ]

# --- #46: удаление данных посетителя ---------------------------------------

async def visible_agent_ids(db: AsyncSession, current_user: AdminUser) -> List[str]:
    """Все агенты, на которых вызывающий может действовать, для sweep в scope workspace.

    Как `list_sessions`: super admin — агенты workspace; member — свои агенты.
    Посетитель один на всех ботов workspace — удаление охватывает все его сессии.
    """
    if current_user.role == "super_admin":
        if not current_user.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current admin has no workspace assigned",
            )
        result = await db.execute(
            select(Agent.id).where(Agent.workspace_id == current_user.workspace_id)
        )
        return [row[0] for row in result.all()]

    result = await db.execute(
        select(AgentMember.agent_id).where(
            AgentMember.admin_user_id == current_user.id
        )
    )
    return [row[0] for row in result.all()]

@router.delete("/admin/visitors/{visitor_id}")

async def delete_visitor(
    visitor_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """#46 — удалить данные посетителя и вернуть точные счётчики.

    Сначала дети, одна транзакция: leads, messages, sessions. Commit только
    после всех DELETE — иначе посетитель не «наполовину» стёрт.

    Посетитель только в чужом workspace → 0 строк, 404 — без подтверждения
    существования чужого visitor.
    """
    visitor_key = (visitor_id or "").strip()
    if not visitor_key:
        raise HTTPException(status_code=404, detail="Visitor not found")

    agent_ids = await visible_agent_ids(db, current_user)
    if not agent_ids:
        raise HTTPException(status_code=404, detail="Visitor not found")

    # Подписанная identity (#46) даёт verified email; sweep лидов по адресу — offline
    # до сессии. Unsigned id не матчит строки — удаление не lookup чужого email.
    email = None
    agent_rows = await db.execute(select(Agent).where(Agent.id.in_(agent_ids)))
    for candidate in agent_rows.scalars().all():
        email = verified_identity_email(candidate, visitor_key)
        if email:
            break

    counts = await delete_visitor_data(
        db, visitor_id=visitor_key, agent_ids=agent_ids, email=email
    )

    if counts["sessions"] == 0 and counts["leads"] == 0:
        # Ничего не матчилось: DELETE без строк, транзакция caller держит чтения агентов.
        await db.rollback()
        raise HTTPException(status_code=404, detail="Visitor not found")

    # #71: каталоги вложений — после commit строк; rollback не трогает байты.
    # Blocking IO вне event loop.
    attachment_session_ids = counts.pop("attachment_session_ids", [])
    attachment_files = 0

    await db.commit()

    if attachment_session_ids:
        attachment_files = await asyncio.to_thread(
            remove_attachment_files, attachment_session_ids
        )

    logger.warning(
        "Админ %s удалил данные посетителя: %s",
        current_user.id,
        counts,
        extra={"event": "visitor.data.deleted_by_admin"},
    )

    return {
        "success": True,
        "visitor_id": visitor_key,
        "deleted": counts,
        "attachment_files": attachment_files,
        # Консоль показывает числа удалённых сессий/сообщений;
        # `total` is what it shows when a single count is asked for.
        "total": sum(counts.values()),
    }


@router.post("/admin/sessions/{session_id}/takeover")

async def takeover_session(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Перехват сессии (takeover).

    #43: takeover — сильная форма handoff: глушит бота *и* фиксирует, кто
    должен отвечать (`mode="human"`).
    """
    session = await resolve_admin_chat_session(db, session_id)

    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    await require_agent_for_admin(db, session.agent_id, current_user)

    session.status = "taken_over"
    set_mode(session, "human")
    session.updated_at = func.now()
    await db.commit()
    await db.refresh(session)

    return {"success": True, "session": serialize_admin_session(session)}


async def _load_operable_session(
    db: AsyncSession, session_id: str, current_user: AdminUser
) -> ChatSession:
    """Сессия, с которой оператор может работать.

    Чужой workspace — тот же 404, что неизвестный id.
    """
    session = await resolve_admin_chat_session(db, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    try:
        await require_agent_for_admin(db, session.agent_id, current_user)
    except HTTPException as error:
        if error.status_code in (403, 404, 410):
            raise HTTPException(status_code=404, detail="Session not found") from error
        raise
    return session


async def _post_human_message(
    db: AsyncSession,
    session: ChatSession,
    content: str,
    current_user: AdminUser,
) -> ChatMessage:
    """Сохранить сообщение оператора и first-reply time (#43)."""
    message = ChatMessage(
        session_id=session.id,
        role="assistant",
        content=content,
        sender_type="human",  # Пометить как сообщение оператора
        sender_id=str(current_user.id),  # Сохранить ID отправителя
    )
    db.add(message)

    session.message_count = (session.message_count or 0) + 1
    session.updated_at = func.now()
    first_human_reply = mark_human_replied(session)
    await db.commit()
    await db.refresh(message)
    await db.refresh(session)

    if first_human_reply:
        logger.info(
            "Первый ответ оператора в сессии %s от админа %s",
            session.id,
            current_user.id,
            extra={"event": "chat.human.first_reply", "session_id": session.id},
        )

    from app.modules.chat.websocket_service import manager

    await manager.publish(
        {
            "type": "new_message",
            "sessionId": session.id,
            "sessionDbId": session.id,
            "sessionPublicId": session.session_id,
            "role": "assistant",
            "content": content,
        }
    )
    return message


@router.post("/admin/sessions/{session_id}/reply")
async def reply_to_session(
    session_id: str,
    request: Request,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Ответ без takeover (#43).

    ``status`` не меняется. ``mode="human"`` и ``human_replied_at`` при первом
    ответе — бот молчит до release в ``ai`` («ответить и отдать боту»).
    """
    body = await request.json()
    content = str(body.get("message") or body.get("content") or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="Missing message")

    session = await _load_operable_session(db, session_id, current_user)

    set_mode(session, "human")
    message = await _post_human_message(db, session, content, current_user)

    return {
        "message_id": message.id,
        "session": serialize_admin_session(session),
    }


@router.post("/admin/sessions/{session_id}/release")
async def release_session_to_ai(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Вернуть диалог боту: ``mode="ai"``.

    taken_over → ``active`` (gate требует оба). terminal status не воскрешаем — `reopen`.
    """
    session = await _load_operable_session(db, session_id, current_user)

    set_mode(session, "ai")
    if session.status == "taken_over":
        session.status = "active"
    session.updated_at = func.now()
    await db.commit()
    # `updated_at` — SQL expression, expire после flush; refresh без lazy IO вне greenlet.
    await db.refresh(session)

    return {"session": serialize_admin_session(session)}


@router.post("/admin/sessions/{session_id}/resolve")
async def resolve_session(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Вопрос закрыт оператором. Не то же, что timeout ``closed``."""
    session = await _load_operable_session(db, session_id, current_user)

    session.status = "resolved"
    session.updated_at = func.now()
    await db.commit()
    # `updated_at` — SQL expression, expire после flush; refresh без lazy IO вне greenlet.
    await db.refresh(session)

    return {"session": serialize_admin_session(session)}


@router.post("/admin/sessions/{session_id}/reopen")
async def reopen_session(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Отменить resolve: ``active`` + ``ai``."""
    session = await _load_operable_session(db, session_id, current_user)

    session.status = "active"
    set_mode(session, "ai")
    session.updated_at = func.now()
    await db.commit()
    # `updated_at` — SQL expression, expire после flush; refresh без lazy IO вне greenlet.
    await db.refresh(session)

    return {"session": serialize_admin_session(session)}


@router.post(
    "/admin/sessions/{session_id}/email-transcript",
    response_model=TranscriptEmailResponse,
)
async def email_session_transcript(
    session_id: str,
    request: Request,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Отправить transcript сессии на contact email — **ровно один раз**.

    Claim через условный `UPDATE ... WHERE transcript_sent_at IS NULL` *до*
    сборки письма: два конкурентных вызова (двойной клик, ручная отправка vs
    закрытие планировщиком, два прогона scheduler) не отправят оба — один
    выигрывает строку, второй видит `already_sent: true` с тем же телом.

    Ненастроенный SMTP — конфигурация, не краш: 503 с локализованным
    "SMTP is not configured" / «SMTP не настроен». Сбой SMTP снимает claim для
    retry и отвечает 502 — никогда 500.
    """
    session = await _load_operable_session(db, session_id, current_user)
    agent = await db.scalar(select(Agent).where(Agent.id == session.agent_id))
    locale = get_locale_from_request(request)

    # Уже отправлено: стабильный ответ без SMTP — повторный клик не шлёт письмо.
    if session.transcript_sent_at is not None:
        return TranscriptEmailResponse(
            success=True,
            sent=False,
            already_sent=True,
            recipient=session.contact_email,
            sent_at=session.transcript_sent_at,
            message=_(TRANSCRIPT_ALREADY_SENT, locale=locale),
        )

    recipient = (session.contact_email or "").strip()
    if not recipient:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_(TRANSCRIPT_NO_CONTACT_EMAIL, locale=locale),
        )

    # SMTP ДО claim: 503 не должен сжечь единственную попытку.
    if not smtp_is_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_(SMTP_NOT_CONFIGURED_MESSAGE, locale=locale),
        )

    messages = (
        await db.execute(
            select(ChatMessage)
            .where(ChatMessage.session_id == session.id)
            .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
        )
    ).scalars().all()

    claimed, sent_at = await touch_transcript_sent(db, session.id)
    if not claimed:
        # Проиграли гонку (второй запрос между check и claim).
        return TranscriptEmailResponse(
            success=True,
            sent=False,
            already_sent=True,
            recipient=recipient,
            sent_at=sent_at,
            message=_(TRANSCRIPT_ALREADY_SENT, locale=locale),
        )

    body = render_transcript(
        agent_name=getattr(agent, "name", None),
        session_public_id=session.session_id,
        messages=messages,
        created_at=session.created_at,
        contact_name=session.contact_name,
    )
    title = getattr(agent, "name", None) or settings.app_name
    try:
        await send_transcript_email(
            recipient=recipient,
            subject=f"{title} — conversation transcript ({session.session_id})",
            body=body,
        )
    except SmtpNotConfigured as error:
        await release_transcript_claim(db, session.id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_(SMTP_NOT_CONFIGURED_MESSAGE, locale=locale),
        ) from error
    except TranscriptSendFailed as error:
        # Claim снят для retry; 502 вместо 500 с traceback.
        await release_transcript_claim(db, session.id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=_(SMTP_SEND_FAILED_MESSAGE, locale=locale),
        ) from error

    logger.info(
        "Транскрипт сессии %s отправлен по email админом %s",
        session.session_id,
        current_user.id,
        extra={"event": "chat.transcript.emailed", "session_id": session.session_id},
    )
    return TranscriptEmailResponse(
        success=True,
        sent=True,
        already_sent=False,
        recipient=recipient,
        sent_at=sent_at,
        message=_(TRANSCRIPT_SENT, locale=locale),
    )

@router.post("/admin/sessions/send")
async def send_session_message(
    request: Request,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Сообщение оператора в сессию.

    #43: takeover больше не обязателен — тот же write path, что у `reply`,
    чтобы ответить на один вопрос без полного перехвата. Маршрут и форма
    ``{"success": True}`` для существующих клиентов не менялись.
    """
    body = await request.json()
    session_id = body.get("session_id")
    content = str(body.get("content") or body.get("message") or "").strip()

    if not session_id or not content:
        raise HTTPException(status_code=400, detail="Missing session_id or content")

    session = await _load_operable_session(db, session_id, current_user)

    set_mode(session, "human")
    message = await _post_human_message(db, session, content, current_user)

    return {"success": True, "message_id": message.id}
