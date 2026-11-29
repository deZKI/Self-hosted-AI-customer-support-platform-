"""Сохранение ответов чата и публикация в WebSocket."""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.exports import Agent, SCRIPTED_MODE
from app.modules.chat.models import ChatMessage, ChatSession
from app.modules.chat.schemas import ChatRequest
from app.modules.chat.services.answer_quality import (
    compute_confidence,
    is_real_question,
    looks_like_fallback,
)
from app.modules.chat.services.attachments import bind_turn_attachments
from app.modules.webhooks.exports import enqueue_webhook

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

    from app.modules.chat.services.websocket import manager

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

    from app.modules.chat.services.websocket import manager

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
