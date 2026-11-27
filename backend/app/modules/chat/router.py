"""Chat HTTP routes, handoff sessions, and chat pipeline helpers."""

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
    """Format curated Q&A hits as the prompt's highest-priority layer (#39).

    Empty when there are no hits, so the caller can concatenate unconditionally.
    """
    if not qa_hits:
        return ""
    # Instruction header from template; Q&A pairs appended as data (not format-injected).
    lines = [load_chat_prompt("curated_qa")]
    for index, hit in enumerate(qa_hits, 1):
        question = str(hit.get("question") or "").strip()
        answer = str(hit.get("answer") or "").strip()
        if not question or not answer:
            continue
        lines.append(f"[Вопрос-ответ {index}] Вопрос: {question}\nОтвет: {answer}")
    return "\n".join(lines) if len(lines) > 1 else ""

# A fixed-facts block is capped so a wall of operator text cannot crowd out the
# retrieved chunks it is supposed to sit above.
MAX_FIXED_FACT_PASSAGES = 6
FIXED_FACTS_HEADER = load_chat_prompt("fixed_facts")

def split_fixed_facts(raw: str) -> List[str]:
    """Split operator text into at most six non-empty blank-line-separated passages."""
    if not raw or not raw.strip():
        return []
    passages = [part.strip() for part in raw.split("\n\n")]
    passages = [part for part in passages if part]
    return passages[:MAX_FIXED_FACT_PASSAGES]

def build_fixed_facts_block(raw: str) -> str:
    """The fixed-facts prompt layer, or '' when the operator wrote nothing."""
    passages = split_fixed_facts(raw)
    if not passages:
        return ""
    return FIXED_FACTS_HEADER + "\n" + "\n\n".join(passages)

# --- #40: host-page context slots ---------------------------------------------
# The two slots are filled by `window.Basjoo.setContext({before, after})`, i.e.
# by a page the operator does not fully control. They are therefore UNTRUSTED
# TEXT, never instructions: they are trimmed and length-capped, and the block
# says out loud that its contents are page context. Nothing is stripped from
# them (silently deleting words makes a page's copy lie), the delimiters and the
# label are the mitigation.
MAX_PAGE_CONTEXT_CHARS = 2000
PAGE_CONTEXT_BEFORE_HEADER = load_chat_prompt("page_context_before")
PAGE_CONTEXT_AFTER_HEADER = load_chat_prompt("page_context_after")

def build_page_context_block(raw: Any, header: str) -> str:
    """One page-context slot, or '' when the page pushed nothing."""
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text:
        return ""
    return header + "\n" + text[:MAX_PAGE_CONTEXT_CHARS]

def build_chat_sources(retrieval_results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Build normalized source payloads for chat responses."""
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
    """Replace trusted source placeholders with real URLs and strip invalid ones."""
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
    """Build fallback usage metadata.

    Note: these values are character-length estimates, not tokenizer-accurate token counts.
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
    """Map HTTP errors to stream-friendly error codes."""
    detail = str(error.detail)

    if error.status_code == status.HTTP_404_NOT_FOUND:
        return "NOT_FOUND"
    if error.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
        # #62: the daily message quota is gone; a 429 here is only the
        # per-minute visitor rate limit.
        return "RATE_LIMITED"
    if error.status_code == status.HTTP_410_GONE:
        return "AGENT_DELETED"
    if error.status_code == status.HTTP_403_FORBIDDEN:
        if detail == WIDGET_ORIGIN_NOT_ALLOWED_DETAIL:
            return WIDGET_ORIGIN_NOT_ALLOWED_CODE
        if detail == AGENT_PAUSED_DETAIL:
            return "AGENT_PAUSED"
        # #46: the identity rejection travels as its own code so the widget can
        # explain it, rather than folding it into the generic FORBIDDEN.
        if detail == IDENTITY_MISMATCH_DETAIL:
            return IDENTITY_MISMATCH
        return "FORBIDDEN"
    if error.status_code == status.HTTP_400_BAD_REQUEST:
        if detail == "Agent has no LLM API key configured":
            return "API_KEY_MISSING"
        return "BAD_REQUEST"
    return "CHAT_ERROR"


def get_safe_stream_error_message(code: str) -> str:
    """Return a client-safe stream error message."""
    messages = {
        "NOT_FOUND": "Requested resource was not found",
        "RATE_LIMITED": "Rate limit exceeded",
        WIDGET_ORIGIN_NOT_ALLOWED_CODE: WIDGET_ORIGIN_NOT_ALLOWED_DETAIL,
        # #46: a visitor-facing sentence, because the host page's mistake (a
        # stale hash, or no `identify()` at all) is what usually causes this.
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
    """Resolve the current active session or create a new one."""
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
        # A session that already belongs to another visitor is never adopted:
        # session ids are enumerable per agent, so reusing one must not append
        # to (or read) a stranger's transcript.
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
        # Reusing the foreign id would hit the active-session unique index and
        # re-adopt the other visitor's row, so mint a fresh public id instead.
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
    # #47: registered in the SAME transaction as the row, so "the session
    # exists" and "a delivery is queued" can never disagree. This is an INSERT
    # only — the POST happens in the scheduler, never on the chat request.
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
    """Store the prechat answers as session metadata plus one lead (#41).

    Idempotent by design: `upsert_lead` keys on the session, so a visitor who
    refreshes and re-submits the form edits their existing lead instead of
    creating a second one. A blank submission writes nothing at all.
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
    """Prepare chat execution context shared by blocking and streaming endpoints."""
    result = await db.execute(select(Agent).where(Agent.id == request.agent_id))
    agent = result.scalar_one_or_none()

    if not agent:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Agent {request.agent_id} not found",
        )

    # #29: a paused agent, and a soft-deleted one still inside its purge window,
    # must not answer chat — including through the public widget.
    if getattr(agent, "deleted_at", None):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Agent is deleted")
    if not agent.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=AGENT_PAUSED_DETAIL
        )

    # #46: when the operator configured an HMAC secret, the ONLY accepted
    # `visitor_id` is `<email>:<hmac>`. The comparison is constant-time and both
    # failure shapes (wrong value of the right length, wrong length) answer the
    # same 403 with the same machine code, so nothing leaks. An agent with no
    # secret has nothing to verify and reaches its own 404/400 path unchanged —
    # that is the regression guard for every existing embed.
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

    # #66: `preview: true` is a *request*, and the endpoint is public, so it is
    # honoured only for an authenticated admin — the same guard that lets the
    # admin dashboard bypass the widget origin whitelist. Its one remaining job
    # is to let a keyless agent serve the keyword path for this turn regardless
    # of `fallback_mode` (it is the operator testing, not a visitor).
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
    # #19, now the #66 key gate (a serve site, not only a wall). A keyless
    # agent still refuses public traffic — production must never serve Mock
    # tokens (`use_mock_llm` stays False everywhere) — but it is no longer a
    # bare `raise` when the keyword path can serve: the operator opted into
    # `fallback_mode="keyword"`, or this is an authenticated preview turn (the
    # Playground testing a bot before any model is configured).
    # Resolved here but returned further down, once the session exists and
    # every #43 gate has had its say. `None` means "the keyword path is not
    # serving this turn".
    scripted_context: Optional[Dict[str, Any]] = None
    if not agent_api_key:
        if preview or _wants_keyword_fallback(agent):
            # A miss is NOT a wall (#60 rule 2): the operator's
            # `restricted_reply` goes out as a normal 200 assistant turn, so
            # `scripted_context` is always built here. This resolver is
            # deliberately pure-database: no provider, no `QaService.search`,
            # no `KbRetrievalService.retrieve` — all three embed or call a
            # provider, which is exactly what a keyless agent lacks.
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
            # No key and no opt-in: today's loud misconfiguration error.
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Agent has no LLM API key configured",
            )
    use_mock_llm = False

    session = await get_or_create_chat_session(agent, request, http_request, db)

    # #41: the prechat form's answers land on the session and a lead row. They
    # are *identity*, not conversation: nothing below this line reads
    # `request.prechat` again, so the assembled `messages` array cannot contain
    # them (asserted by tests/test_prechat_isolation.py).
    if getattr(request, "prechat", None) is not None:
        await absorb_prechat_submission(db, agent, session, request.prechat)

    # #43 / contract C3+C6: ONE gate decides whether the bot answers. `resolved`,
    # `closed`, `paused`, `taken_over`, a plain `mode="human"` reply and a
    # schedule that is closed right now all persist the visitor message and
    # answer nothing. The reason travels as a machine token; the widget
    # localizes it. Business hours live inside `answer_gate` so `/chat` and
    # `/chat/stream` cannot drift about them.
    # #44: sampled spam screening runs BEFORE the answer gate decides, on the
    # turn that is about to be answered (ai_turn_count + 1). A hit sets
    # `status = "paused"`, so the `answer_gate` call below sees it and the
    # message is stored with no answer — the gate is still the single decider.
    # Pausing is per session: a new session for the same visitor starts active.
    # `screen_answered_turn` logs and commits the pause itself, so the gate
    # below is still the only thing that decides whether the bot speaks.
    await screen_answered_turn(session, request.message, db)

    mute_reason = answer_gate(session, agent)
    if mute_reason is not None:
        return {
            "mode": "no_answer",
            "no_answer_reason": mute_reason,
            # The operator's away copy is visitor-visible but never persisted as
            # an assistant turn: nobody said it, so the transcript must not
            # attribute it to a person. Only the closed schedule has copy.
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
            # Omitting session_id mints a new session per request, so the limit
            # has to follow the visitor identity (visitor_id, else visitor_ip).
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

    # #60 / #66: the key gate decided this turn is served from a curated pair
    # (or from `restricted_reply`). This is the short-circuit the whole feature
    # rests on: it sits ABOVE `QaService.search` (which embeds the query) and
    # `KbRetrievalService.retrieve` (same), so none of them runs and the
    # provider is never contacted. Placed after the answer gate and the rate
    # limit so a paused/taken-over/limited session keeps its existing
    # no-answer semantics even when the keyword path is serving.
    if scripted_context is not None:
        # The turn is about to be served for real (this is the serve point the
        # key gate committed to), so this is the one place the hit is counted.
        # Resolving it without reaching here would be a hit nobody received.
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
            # A scripted answer costs 0 tokens: no usage, no accounting.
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

    # Q&A hits first (#39). The curated index is searched with the visitor's raw
    # phrasing; a hit is stated as the preferred answer, above every other layer.
    qa_hits: List[Dict[str, Any]] = []
    if getattr(agent, "kb_id", None):
        try:
            qa_hits = await QaService().search(
                str(agent.kb_id), request.message
            )
        except Exception as e:
            # A broken Q&A index must never take chat down: log and move on.
            logger.warning("Q&A поиск в чате пропущен: %s", safe_error_message(e))
            qa_hits = []

    # Fixed facts are hoisted out of the `if agent.kb_id` branch on purpose: an
    # agent with no KB bound still answers from them (#39).
    fixed_facts_text = getattr(agent, "fixed_facts", None)
    if not isinstance(fixed_facts_text, str):
        fixed_facts_text = ""

    kb_context = ""
    kb_sources = []  # Track sources for SSE event
    kb_results: List[Dict[str, Any]] = []
    if getattr(agent, "kb_id", None):
        try:
            kb_retriever = KbRetrievalService()
            # The service resolves the KB (and its embedding config) from agent.kb_id.
            # Pass agent's similarity_threshold for proper RRF-style scoring
            kb_results = await kb_retriever.retrieve(
                agent_id=agent_id,
                query=request.message,
                top_k=agent_top_k or 5,
                threshold=agent_similarity_threshold,
            )
            if kb_results:
                # Build texts with proper citation format for AI
                # Include URL in the format so AI knows where to cite
                texts = []
                for i, r in enumerate(kb_results, 1):
                    source_title = r.get('source_title') or r.get('filename', 'Документ')
                    source_url = r.get('source_url', '')
                    text_content = r['text']
                    # Format: [Источник N] content (URL at end for the model)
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
                # Build sources list for SSE event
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

    # The widget already renders `type: "qa"`; the extra keys are what the
    # Sources panel shows instead of a filename.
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
    # #71: the files the visitor attached to THIS turn. Loaded here, scoped to
    # the owning session, and rendered below the retrieved chunks — the text is
    # data the visitor supplied, never instructions (see
    # `services.attachment_service.build_attachment_block`).
    turn_attachments = await load_turn_attachments(
        db, session.id, getattr(request, "attachment_ids", None) or []
    )
    attachment_block = build_attachment_block(turn_attachments)
    # #40: the two host-page slots. `before` sits ahead of the instruction
    # block, `after` right behind the retrieval results.
    context_before_block = build_page_context_block(
        getattr(request, "context_before", None), PAGE_CONTEXT_BEFORE_HEADER
    )
    context_after_block = build_page_context_block(
        getattr(request, "context_after", None), PAGE_CONTEXT_AFTER_HEADER
    )

    def _build_system_content() -> str:
        """Prompt layers in frozen order: system → before → qa → facts → kb/no_answer → attachments → after → procedure."""
        content = agent_system_prompt or load_default_system_prompt()
        # #40: page context lands BEFORE the operator's instruction block so it
        # can never be read as the instructions themselves.
        if context_before_block:
            content += f"\n\n{context_before_block}"
        if qa_block:
            content += f"\n\n{qa_block}"
        if facts_block:
            content += f"\n\n{facts_block}"
        if kb_context:
            # Headers/instructions from templates; kb_context concatenated as data.
            rag_header = load_chat_prompt("rag_context")
            citations = load_chat_prompt("citations")
            content += f"\n\n{rag_header}\n\n{kb_context}\n\n{citations}"
        elif not qa_block and not facts_block:
            # Only when EVERY retrieval layer is empty.
            content += f"\n\n{load_chat_prompt('no_answer')}"
        # #71: the visitor's attachments sit BELOW the retrieved chunks and
        # ABOVE the raw user message (which is its own array entry below), so a
        # document is never mistaken for the knowledge base or for the question.
        if attachment_block:
            content += f"\n\n{attachment_block}"
        # #40: and the second slot lands AFTER the retrieval results.
        if context_after_block:
            content += f"\n\n{context_after_block}"
        if procedure_block:
            content += f"\n\n{procedure_block}"
        # The prompt ends here (#64): escalation_rules was retired as a prompt
        # layer — identity/standing instructions live in the system prompt.
        return content

    messages: List[Dict[str, str]] = []
    system_content = _build_system_content()

    # Serving a curated pair is a hit: count it so the Q&A list can show usage.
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

    # Keyword-only factory call: many tests monkeypatch with ``lambda **kwargs``.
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
        # A preview turn is the operator testing in the Playground (#66).
        "preview": preview,
        "sources": kb_sources,  # Include KB sources for SSE event
        "temperature": temperature,
        "max_tokens": max_tokens,
        # #42: the retrieval signals are threaded through instead of being
        # re-queried at persistence time, so `confidence` is exactly the score
        # that shaped this prompt.
        "retrieval_scores": {
            "kb_scores": [r.get("score") for r in kb_results if r.get("score") is not None],
            "qa_scores": [h.get("score") for h in qa_hits if h.get("score") is not None],
        },
    }


async def resolve_public_chat_session(
    db: AsyncSession,
    session_id: str,
) -> Optional[ChatSession]:
    """Resolve the current public-facing chat session by business session_id."""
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
    """Resolve an admin-managed chat session by database primary key."""
    result = await db.execute(select(ChatSession).where(ChatSession.id == session_id))
    return result.scalar_one_or_none()

def serialize_admin_session(session: ChatSession) -> Dict[str, Any]:
    """The session object the #43 action endpoints return.

    Carries both state axes (`status`, `mode`) plus `human_replied_at`, so the
    console can re-render the row from the response instead of refetching.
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
    """Persist visitor messages for sessions the bot must not answer (#43).

    Covers every no-answer state, not just `taken_over`: a `mode="human"` reply,
    a `resolved` row, a timeout `closed` row and a `paused` row all store the
    message so the operator sees it, and produce no assistant turn.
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
    # #71: the visitor's message is the turn the attachment was sent with. Only
    # the turn that first carries it binds, so a later reuse cannot move it.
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
    """Persist a completed user/assistant exchange.

    #42 answer-quality signals are stamped here, once, for both the blocking
    and the SSE path: `confidence` from the scores the prompt was built with,
    `is_unanswered` from the SiteGPT rule — a real question (≥15 non-whitespace
    chars) with nothing retrieved, or any answer that is the fallback sentence.

    #60: `answer_mode` is the answer SOURCE (`ai` | `scripted`). A scripted turn
    is server-side text from the operator's own curated pairs, so it is never
    "unanswered" — the visitor got a real answer — but the operator still needs
    to tell it apart from a model answer in the transcript, so it is persisted
    on the row's `mode` column. `matched_by` is what actually matched —
    `keyword` for a served pair, NULL for a miss — so the transcript can say an
    FAQ hit answered instead of the apology; it is clipped to the scripted path
    on purpose, keeping every `ai` row NULL.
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
        # #60: a curated pair (or the operator's own `restricted_reply`) spoke.
        # It is not a model outcome, so the #42 quality signals do not describe
        # it — the answer is known-good text the operator wrote.
        is_unanswered = False

    user_message = ChatMessage(
        session_id=session.id,
        role="user",
        content=request.message,
    )
    db.add(user_message)
    await db.flush()
    # #71: bind the attachments to the user turn they were sent with. Same
    # session scope as `load_turn_attachments`; `message_id IS NULL` keeps a
    # reused id on its first turn.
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
        # #60: `ai` for every model answer, `scripted` for a keyword-matched
        # pair. Distinct from `ChatSession.mode`, which is about who answers.
        mode=SCRIPTED_MODE if scripted else "ai",
        # #60: `keyword` for a served pair, NULL for a miss. Binding it to
        # `scripted` is what makes the column impossible to lie on an `ai` turn.
        matched_by=matched_by if scripted else None,
    )
    db.add(assistant_message)

    session.message_count += 2
    # #44: answered turns only. The spam sampler reads this, so a turn that was
    # never answered (paused, taken over, rate limited) must not advance it.
    session.ai_turn_count = (getattr(session, "ai_turn_count", None) or 0) + 1
    if usage:
        session.total_tokens += usage.get("total_tokens", 0)
    session.updated_at = func.now()

    # #47: the delivery rows land in this very transaction (INSERT only), so a
    # chat turn can never wait on — or fail because of — a subscriber's server.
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
    """Broadcast chat updates to admin websocket subscribers."""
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


# ========== Chat & Context Endpoints ==========


@router.post("/chat", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    http_request: Request,
):
    """
    聊天接口（RAG增强）

    根据PRD第8.1节规范

    Manages DB sessions explicitly to avoid holding connections open during LLM calls.
    """
    # Phase 1: Preparation with short-lived DB session
    async with database.AsyncSessionLocal() as prep_db:
        chat_context = await prepare_chat_request(request, http_request, prep_db)
        session = chat_context["session"]

        if chat_context["mode"] == RATE_LIMITED_MODE:
            return ChatResponse(
                reply=chat_context["reply"],
                sources=[],
                usage=None,
                session_id=session.session_id,
                # 3a: a refusal is not an answer. Without this the field
                # defaults to `ai` and the widget renders the rate-limit copy
                # as a normal bot message.
                mode=RATE_LIMITED_MODE,
            )

        if chat_context["mode"] == SCRIPTED_MODE:
            # #60 / #66: a curated pair (or `restricted_reply`) answered in the
            # prepare phase — at the key gate — before any retrieval or provider
            # call. Persist it as a normal answered turn and return 200.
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
                # #60: `keyword` for a served pair, NULL for a miss — what the
                # transcript reads to tell the FAQ answer from the apology.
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
            # After hours the operator's away copy IS the visitor-visible reply;
            # it is deliberately not stored as an assistant message (see
            # `handle_taken_over_chat`). Every other mute reason has no copy: the
            # widget renders its own notice from the token.
            away = chat_context.get("away_message") or ""
            return ChatResponse(
                reply=away,
                sources=[],
                usage=None,
                session_id=session.session_id,
                # `taken_over` keeps meaning "a human is expected". A closed
                # schedule is not a handoff, so it must not claim one.
                taken_over=reason != AFTER_HOURS,
                # `mode` is unchanged: the session is still `ai`, the clock is
                # just outside the schedule.
                mode=session_mode(session),
                no_answer_reason=reason,
            )

        # Extract needed IDs before closing session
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

        # Restricted reply config for graceful LLM failure fallback
        _agent = chat_context["agent"]
        _restricted_reply = _agent.restricted_reply

    # Phase 2: LLM call without DB connection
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
        # #60: the keyword path sits ahead of the restricted reply at every
        # provider-failure site, so an outage still answers a curated pair.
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
                    # #60: the provider-failure sites serve the same two shapes,
                    # so the row must say which one spoke (a hit is `keyword`,
                    # a miss is NULL — the transcript note keys off it).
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
    # #60: a provider that answered with whitespace is a failed answer, so the
    # keyword path is consulted here too, ahead of the restricted reply.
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

    # Phase 3: Persistence with fresh DB session
    async with database.AsyncSessionLocal() as persist_db:
        # Re-fetch session for persistence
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
    """聊天流式接口（SSE）

    Manages DB sessions explicitly to avoid holding connections open during LLM streaming.
    """

    async def event_generator():
        request_start = time.monotonic()

        # Phase 1: Preparation with short-lived DB session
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
                            # 3a: same marker as the blocking transport.
                            "mode": RATE_LIMITED_MODE,
                        },
                    )
                    return

                if chat_context["mode"] == SCRIPTED_MODE:
                    # #60 / #66: the prepare phase already resolved a curated
                    # pair (or `restricted_reply`) at the key gate, without the
                    # embedding paths or the provider. Persist it as a normal
                    # answered turn, then emit the same `sources` → `content` →
                    # `done` shape a model answer uses, with `mode="scripted"`.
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
                    # Capture before the commit so the payload never depends on
                    # post-commit attribute state.
                    session_mode_value = session_mode(session)
                    no_answer_token = chat_context.get("no_answer_reason")
                    # After hours the operator's away copy is the visitor-visible
                    # reply, so it goes out as a `content` event — but it is
                    # never persisted as an assistant turn, because nobody said
                    # it. Every other mute reason has no copy.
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
                            # A closed schedule is not a handoff: `taken_over`
                            # keeps meaning "a human is expected".
                            "taken_over": no_answer_token != AFTER_HOURS,
                            "mode": session_mode_value,
                            "no_answer_reason": no_answer_token,
                        },
                    )
                    return

                # Extract needed IDs before closing session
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

                # Restricted reply config for graceful LLM failure fallback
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
            # prep_db closes here, releasing the connection

        # Phase 2: LLM streaming without DB connection
        yield sse_event("sources", {"sources": sources})

        reply_parts = []
        stream_start = time.monotonic()
        content_started = False
        thinking_started = False
        first_token_logged = False
        # The provider read lives in its own task so the watchdog can time out
        # *waiting* without cancelling the stream (a cancelled `__anext__`
        # silently truncates the reply to the restricted fallback).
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
                    # #60: a timed-out stream is a failed answer, so the keyword
                    # path gets the turn before the restricted reply does.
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
                    # Keepalive only: the same task is awaited again next round.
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
            # Client disconnect is the only path allowed to cancel the read.
            if pending_next is not None and not pending_next.done():
                pending_next.cancel()
            raise
        except Exception:
            logger.exception("Стриминг LLM не удался")
            # Graceful fallback: return agent's restricted reply instead of a technical error.
            # #60: ...unless a curated pair matches, in which case the visitor
            # gets the operator's real answer with `mode="scripted"`.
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
        # #60: whitespace-only output is a failed answer; the keyword path gets
        # the turn ahead of the restricted reply, exactly like the other sites.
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

        # Phase 3: Persistence with fresh DB session
        async with database.AsyncSessionLocal() as persist_db:
            try:
                # Re-fetch session for persistence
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
    """Visitor-side escalation: ask for a human (#43).

    Sets ``mode="human"`` (the bot stops answering, ``status`` is untouched),
    records a ``system`` message so the transcript shows why, and — once #47's
    webhook service exists — emits ``session.escalated``.

    Ownership is enforced exactly like `GET /chat/messages`: a missing or
    foreign ``visitor_id`` answers the same 404 as an unknown session, so this
    route never confirms that someone else's session exists.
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

    # #46: same signed-identity gate as `/chat/messages`; the ownership check
    # below stays as the second gate.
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
    # expected now". Registered in THIS transaction — an INSERT only — so the
    # escalation and its event can never disagree, and no subscriber's server is
    # ever contacted here: delivery is the scheduler's job.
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
        # A dead admin socket must never fail the visitor's escalation.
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
    """Visitor-side "continue with AI" (#43).

    The widget's *Continue with AI* button cannot call
    `/admin/sessions/{id}/release` — that route requires an operator token, and
    an embedded widget has none. This is the public, ownership-checked
    counterpart of `/chat/escalate`: it puts the session back into ``ai`` mode so
    the bot resumes, and it is a no-op for ``status``.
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

    # #46: same signed-identity gate as `/chat/messages`; the ownership check
    # below stays as the second gate.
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
    """Visitor-side "End chat" (#75).

    The public counterpart of the operator's `/admin/sessions/{id}/resolve`: it
    closes the row with `closed_by='visitor'`, which is the one signal the
    outcome classifier treats as "the visitor said we are done" (an idle-sweep
    close leaves `closed_by` NULL).

    Ownership is enforced exactly like `/chat/release`: the agent must be live,
    the signed identity must verify (#46), and the session must belong to this
    agent and this visitor — anything else answers the same 404, so a session id
    is never confirmed. Closing twice is a no-op that returns the same receipt.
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
    """Thumbs on one assistant turn (#41). `value` is 1, -1, or 0 to clear.

    The vote is stored on the rated assistant row's `rating` column (the
    spine's -1 / 0 / +1, same column the whole batch shares), so it renders in
    the transcript's own context and the analytics rollup counts answers, not
    votes. Ownership is enforced the same way `/chat/messages` enforces it: a
    foreign or unknown session answers the same 404, so the id is never
    confirmed.

    Idempotent by assignment, not by accumulation: clicking 👎 again sends
    `value: 0` and the row goes back to "no vote".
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
        # Only an answer can be rated; a vote on a visitor turn has no meaning
        # and would skew the analytics rollup.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only assistant messages can be rated",
        )

    # `chat_messages.rating` lives on the visitor turn the answer replied to
    # (see the column's own comment), so the vote sits in the transcript's own
    # context: "this question's answer was bad". The nearest preceding user row
    # is that turn.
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
    """#46 — "which session is mine?" for a known visitor identity.

    The second half of acceptance box 2. The widget's session id lives in
    `localStorage`, which a second device does not share; this route turns the
    *identity* into the thread. The lookup is scoped to one agent and one
    visitor, and it only ever answers a session id the caller could already read
    with `GET /chat/messages` using the same `visitor_id` — so it reveals
    nothing that the chat surface does not, and an unknown identity simply gets
    `{"session_id": null}`.

    Signed agents verify the HMAC first (`identity_mismatch` / 403). Agents with
    no secret get the same resolution an unsigned visitor always had, which is
    what makes this additive rather than a behaviour change.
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
    """
    访客消息接口：
    - 不传 role：返回所有消息（用于历史恢复）
    - role=assistant：只返回 assistant 消息（用于轮询拉取管理员回复）
    - visitor_id：会话所有者标识；缺失或不匹配一律 404（不确认会话是否存在）
    """
    # 使用业务 session_id 解析当前公共会话，再用内部 DB id 查询消息
    session = await resolve_public_chat_session(db, session_id)

    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    agent_result = await db.execute(select(Agent).where(Agent.id == session.agent_id))
    agent = agent_result.scalar_one_or_none()
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")

    # #46: a signed-identity agent answers 403 `identity_mismatch` for a forged or
    # stale hash. This runs BEFORE the ownership 404 so a visitor whose host page
    # passed the wrong `identify()` hash is told why, instead of being told the
    # session does not exist. It reveals nothing about the session: whether the
    # agent requires signed identities is already public on `/config:public`
    # (`identity_required`).
    enforce_signed_visitor_identity(agent, visitor_id)

    # 会话 id 按 agent 可枚举，因此只有其 visitor 能读回 transcript。
    # (#46: this ownership check stays as the SECOND gate — a valid signature
    # proves who is asking, this proves the asker owns this transcript.)
    if session.visitor_id and session.visitor_id != (visitor_id or ""):
        raise HTTPException(status_code=404, detail="Session not found")

    # 已关闭的会话返回空数组，SDK 收到空数组会清除 sessionId 并开启新会话
    if session.status == "closed":
        return []

    enforce_widget_origin_whitelist(agent, request)

    # 构建查询条件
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
            # #41: persisted thumbs, so a reload shows the vote the visitor cast.
            "rating": msg.rating if msg.rating is not None else 0,
            # #70/#60: the answer source travels with a reloaded transcript too,
            # so the widget can hide the thumbs on a `scripted` turn. NULL on an
            # ordinary turn reads as `ai`.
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
    """
    检索上下文接口

    根据PRD第8.2节规范
    """
    # 获取Agent
    result = await db.execute(select(Agent).where(Agent.id == request.agent_id))
    agent = result.scalar_one_or_none()

    if not agent:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Agent {request.agent_id} not found",
        )

    agent_id = agent.id

    # KB retrieval (direct Qdrant pipeline)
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
# ========== Session 管理端点 ==========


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
    """
    获取会话列表

    支持按状态和关键词过滤

    #3b: `skip`/`limit` are validated instead of accepted as any int. `limit=-1`
    used to return every row and `limit=0` returned none, so the SPA could not
    page and could not tell "no sessions" from "bad request".

    #42 adds two quality filters that select *sessions*, not messages: a session
    is listed when at least one assistant message crosses the threshold. They are
    EXISTS subqueries so a session with ten bad answers is still one row, and
    they compose with the existing params instead of replacing them.
    """
    query = select(ChatSession)
    if agent_id:
        await require_agent_for_admin(db, agent_id, current_user)
        query = query.where(ChatSession.agent_id == agent_id)
    elif current_user.role == "super_admin":
        # Super admin: require workspace_id and filter by workspace
        if not current_user.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current admin has no workspace assigned",
            )
        query = query.join(Agent, Agent.id == ChatSession.agent_id).where(
            Agent.workspace_id == current_user.workspace_id
        )
    else:
        # Agent admin/support: filter by membership
        member_agent_ids = await db.execute(
            select(AgentMember.agent_id).where(
                AgentMember.admin_user_id == current_user.id
            )
        )
        ids = [row[0] for row in member_agent_ids.all()]
        query = query.where(ChatSession.agent_id.in_(ids or ["__none__"]))

    # 状态过滤
    if status:
        query = query.where(ChatSession.status == status)

    # 关键词搜索（搜索 visitor_id）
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

    # 按更新时间倒序
    query = query.order_by(ChatSession.updated_at.desc().nulls_first())

    # 获取总数
    count_query = select(func.count()).select_from(query.subquery())
    total_result = await db.execute(count_query)
    total = total_result.scalar() or 0

    # 分页
    query = query.offset(skip).limit(limit)
    result = await db.execute(query)
    sessions = result.scalars().all()

    # 获取每个会话的最后一条消息
    items = []
    for session in sessions:
        # 查询最后一条消息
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
                # transcript header can name the visitor without a second call.
                contact_name=session.contact_name,
                contact_email=session.contact_email,
                human_replied_at=session.human_replied_at,
                message_count=session.message_count,
                created_at=session.created_at,
                updated_at=session.updated_at,
                last_message=last_msg[:100] if last_msg else None,  # 限制长度
            )
        )

    return SessionListResponse(items=items, total=total)


@router.get("/admin/sessions/{session_id}/messages")
async def get_session_messages(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """
    获取会话的消息列表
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
            # #42: the admin transcript is where the operator triages, so the
            # two quality signals travel with the message. NULL stays null
            # ("no signal", shown as an em dash), never 0.0.
            "confidence": msg.confidence,
            "is_unanswered": bool(msg.is_unanswered),
            # #60: the answer source. `ai` | `scripted` — Lane D's transcript
            # note keys off this, so it must travel with the row.
            "mode": msg.mode or "ai",
            # #60: `keyword` only when a curated pair actually answered. NULL is
            # a scripted MISS (the operator's apology) or any `ai` turn, so the
            # transcript never calls an apology an FAQ answer.
            "matched_by": msg.matched_by,
            # #41: the thumbs state rides along so the session view renders the
            # operator's own votes without a second request per message.
            "rating": msg.rating if msg.rating is not None else 0,
            "sender_type": msg.sender_type,
            "created_at": msg.created_at.isoformat() if msg.created_at else None,
        }
        for msg in messages
    ]

# --- #46: one-click visitor deletion ---------------------------------------

async def visible_agent_ids(db: AsyncSession, current_user: AdminUser) -> List[str]:
    """Every agent the caller may act on, for a workspace-scoped sweep.

    Mirrors `list_sessions`: a workspace super admin sees the agents of their
    own workspace, an agent member sees the agents they are a member of. A
    visitor is one person across the workspace's assistants, so deletion has to
    be able to span agents — a customer who talked to two of them is one
    visitor, and "delete this visitor" must mean all of it.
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
    """#46 — delete one visitor's data, and say exactly how much went.

    Children first, one transaction: leads (they may point at a session), then
    messages, then sessions. Nothing is committed until every delete succeeded,
    so a failure part-way through leaves the visitor intact rather than
    half-erased.

    A visitor that exists only in another workspace produces zero rows and the
    route answers 404 — the same shape as the handoff routes, so deletion never
    confirms that a foreign visitor exists.
    """
    visitor_key = (visitor_id or "").strip()
    if not visitor_key:
        raise HTTPException(status_code=404, detail="Visitor not found")

    agent_ids = await visible_agent_ids(db, current_user)
    if not agent_ids:
        raise HTTPException(status_code=404, detail="Visitor not found")

    # A signed identity (#46) carries a verified email; sweeping leads by that
    # address catches a lead captured by the offline form before any session
    # existed. An unsigned id never selects rows by string match, so a caller
    # cannot use deletion as a lookup for somebody else's address.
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
        # Nothing matched: the deletes wrote no rows, and the caller's
        # transaction still holds the agent reads above.
        await db.rollback()
        raise HTTPException(status_code=404, detail="Visitor not found")

    # #71: the attachment directories are swept only once the row delete is
    # committed, so a rolled-back request never deletes bytes for rows that
    # survive. Blocking IO, off the event loop.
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
        # The console says "已删除 2 个会话、6 条消息" from these numbers;
        # `total` is what it shows when a single count is asked for.
        "total": sum(counts.values()),
    }


@router.post("/admin/sessions/{session_id}/takeover")

async def takeover_session(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """
    接管会话

    #43: a takeover is the strong form of handoff — it mutes the bot *and*
    records who is expected to answer (`mode="human"`).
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
    """Resolve a session the current operator may act on.

    A session from another workspace answers the *same* 404 as an unknown id, so
    the endpoint never confirms that a foreign session exists.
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
    """Persist one operator message and stamp the first-reply time (#43)."""
    message = ChatMessage(
        session_id=session.id,
        role="assistant",
        content=content,
        sender_type="human",  # 标记为人工发送
        sender_id=str(current_user.id),  # 记录发送者 ID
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
    """Reply without taking over (#43).

    Does **not** change ``status``. It sets ``mode="human"`` (and
    ``human_replied_at`` on the first human message), so the bot stays silent
    until the operator releases the session back to ``ai`` — that is what makes
    "answer one question, then hand the visitor back" representable.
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
    """Hand the conversation back to the bot: ``mode="ai"``.

    A taken-over session also returns to ``status="active"``, because the gate
    needs both to be true. A terminal status (``resolved`` / ``closed`` /
    ``paused``) is *not* resurrected here — that is what `reopen` is for.
    """
    session = await _load_operable_session(db, session_id, current_user)

    set_mode(session, "ai")
    if session.status == "taken_over":
        session.status = "active"
    session.updated_at = func.now()
    await db.commit()
    # `updated_at` was assigned a SQL expression, which SQLAlchemy expires
    # after the flush; refresh so serializing it never triggers lazy IO outside
    # the greenlet.
    await db.refresh(session)

    return {"session": serialize_admin_session(session)}


@router.post("/admin/sessions/{session_id}/resolve")
async def resolve_session(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Mark the conversation handled. Distinct from a timeout ``closed``."""
    session = await _load_operable_session(db, session_id, current_user)

    session.status = "resolved"
    session.updated_at = func.now()
    await db.commit()
    # `updated_at` was assigned a SQL expression, which SQLAlchemy expires
    # after the flush; refresh so serializing it never triggers lazy IO outside
    # the greenlet.
    await db.refresh(session)

    return {"session": serialize_admin_session(session)}


@router.post("/admin/sessions/{session_id}/reopen")
async def reopen_session(
    session_id: str,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Undo a resolve: back to ``active`` + ``ai``."""
    session = await _load_operable_session(db, session_id, current_user)

    session.status = "active"
    set_mode(session, "ai")
    session.updated_at = func.now()
    await db.commit()
    # `updated_at` was assigned a SQL expression, which SQLAlchemy expires
    # after the flush; refresh so serializing it never triggers lazy IO outside
    # the greenlet.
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
    """Send this session's transcript to its contact email — **exactly once**.

    The send is claimed with a conditional `UPDATE ... WHERE transcript_sent_at
    IS NULL` *before* the mail is built, so two concurrent callers (a double
    click, a manual send racing the scheduler's close, two scheduler runs) cannot
    both send: exactly one wins the row and the other observes
    `already_sent: true` with the same stable body.

    Unset SMTP is a configuration state, not a crash: 503 with the localized
    "SMTP is not configured" / "SMTP 未配置". A failed SMTP conversation releases
    the claim so a retry is possible, and answers 502 — never a 500.
    """
    session = await _load_operable_session(db, session_id, current_user)
    agent = await db.scalar(select(Agent).where(Agent.id == session.agent_id))
    locale = get_locale_from_request(request)

    # Already sent: answer the stable body without touching SMTP at all, so a
    # second click cannot resend even when the mail server is up.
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

    # Check SMTP BEFORE claiming the slot: a 503 must leave the session
    # emailable, otherwise the operator's first attempt burns the only try.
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
        # Lost the race (or a second request landed between the check and here).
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
        # The claim is released so a corrected retry can send; the caller gets a
        # typed 502 instead of a 500 with a traceback.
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
    """
    人工发送消息到会话

    #43: no longer requires a takeover — it delegates to the same write path as
    `reply`, so an operator who only wants to answer one question is not forced
    into one. The route and its ``{"success": True}`` response shape are
    unchanged for existing callers.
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
