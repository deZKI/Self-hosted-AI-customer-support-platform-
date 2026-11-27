"""HTTP-контроллеры чата: только HTTP, валидация, вызов сервисов."""

from __future__ import annotations

import asyncio
import time
from typing import Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    status,
)
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

import app.core.database as database
from app.core.database import get_db
from app.core.logging import safe_error_message
from app.modules.agents.exports import (
    RATE_LIMITED_MODE,
    SCRIPTED_MODE,
    STREAM_FIRST_TOKEN_TIMEOUT_SECONDS,
    STREAM_MAX_DURATION_SECONDS,
    Agent,
    _failure_scripted_turn,
    enforce_signed_visitor_identity,
    enforce_widget_origin_whitelist,
    logger,
)
from app.modules.chat.entities import MessageFeedbackPayload
from app.modules.chat.models import ChatMessage, ChatSession
from app.modules.chat.schemas import (
    ChatRequest,
    ChatResponse,
    ContextRequest,
    ContextResponse,
    MessageFeedbackRequest,
)
from app.modules.chat.services.answer_quality import (
    DEFAULT_EMPTY_ANSWER_REPLY,
    DEFAULT_RESTRICTED_REPLY,
)
from app.modules.chat.services.chat import prepare_chat_request
from app.modules.chat.services.handoff import (
    AFTER_HOURS,
    session_mode,
    set_mode,
)
from app.modules.chat.services.persistence import (
    handle_taken_over_chat,
    persist_chat_response,
    publish_chat_response,
)
from app.modules.chat.services.prompts.builder import (
    build_chat_usage,
    replace_source_placeholders,
)
from app.modules.chat.services.sessions import (
    resolve_public_chat_session,
)
from app.modules.chat.services.streaming import (
    get_safe_stream_error_message,
    get_stream_error_code,
    sse_event,
)
from app.modules.knowledge.exports import KbRetrievalService
from app.modules.webhooks.exports import enqueue_webhook


router = APIRouter(prefix="/api/v1")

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
        from app.modules.chat.services.websocket import manager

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

