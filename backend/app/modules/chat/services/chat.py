"""Сценарий чата: подготовка контекста и сохранение ответа."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, Request, status
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import DEFAULT_AGENT_MAX_TOKENS
from app.core.logging import safe_error_message
from app.integrations.llm import get_llm_service
from app.modules.agents.exports import (
    RATE_LIMITED_MODE,
    SCRIPTED_MODE,
    agent_paused_forbidden,
    api_key_missing_bad_request,
    build_scripted_turn,
    enforce_signed_visitor_identity,
    enforce_widget_origin_whitelist,
    get_agent_plaintext_keys,
    get_restricted_reply,
    keyword_mode_enabled,
    logger,
    resolve_active_procedure,
    load_default_system_prompt,
)
from app.modules.agents.exceptions import agent_deleted_gone
from app.modules.agents.exports import AgentRepository
from app.modules.auth.exports import AuthService
from app.modules.chat.models import ChatMessage, ChatSession
from app.modules.chat.models.session import AFTER_HOURS
from app.modules.chat.repositories.message_repository import ChatMessageRepository
from app.modules.chat.schemas import ChatRequest
from app.modules.chat.services.answer_quality import (
    DEFAULT_RATE_LIMIT_REPLY,
    compute_confidence,
    is_real_question,
    looks_like_fallback,
)
from app.modules.chat.services.attachments import (
    AttachmentService,
    build_attachment_block,
)
from app.modules.agents.business_hours import (
    away_message as business_hours_away_message,
    is_online,
)
from app.modules.chat.services.prompts.builder import (
    PAGE_CONTEXT_AFTER_HEADER,
    PAGE_CONTEXT_BEFORE_HEADER,
    build_fixed_facts_block,
    build_page_context_block,
    build_qa_prompt_block,
)
from app.modules.chat.services.prompts.templates import load_chat_prompt
from app.modules.chat.services.sessions import ChatSessionService
from app.modules.chat.services.spam_check import screen_answered_turn
from app.modules.knowledge.exports import KbRetrievalService, QaService
from app.modules.webhooks.exports import enqueue_webhook


def answer_gate(session, agent=None, now=None) -> Optional[str]:
    """Единый гейт ответа: ``None`` — бот отвечает, иначе причина молчания."""
    if session is None:
        return "missing"
    if not session.should_ai_answer():
        return session.no_answer_reason() or getattr(session, "status", None) or "missing"
    if not is_online(agent, now):
        return AFTER_HOURS
    return None


class ChatService:
    """Сценарий чата: подготовка контекста и сохранение ответа."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._messages = ChatMessageRepository(db)

    async def prepare_request(
        self, request: ChatRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Контекст исполнения чата для blocking и streaming эндпоинтов."""
        agent = await AgentRepository(self._db).get_by_id(request.agent_id)

        if not agent:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Agent {request.agent_id} not found",
            )

        # #29: пауза и soft-delete в окне purge — чат не отвечает, в т.ч. публичный виджет.
        if agent.is_deleted:
            raise agent_deleted_gone()
        if not agent.is_active:
            raise agent_paused_forbidden()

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
                    admin_user = await AuthService(self._db).get_current_admin(token)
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
            if preview or keyword_mode_enabled(agent):
                # Miss — не wall (#60.2): `restricted_reply` как 200 assistant.
                # Чисто БД: без провайдера, `QaService.search`, `KbRetrievalService`.
                scripted_context = await build_scripted_turn(
                    agent, request.message, self._db, force=preview
                )
                logger.info(
                    "У агента %s нет LLM-ключа — отдаётся scripted %s",
                    agent.id,
                    "hit" if scripted_context["qa_id"] else "restricted reply",
                    extra={"event": "chat.scripted.served", "agent_id": agent.id},
                )
            else:
                # Нет ключа и opt-in — явная ошибка misconfiguration.
                raise api_key_missing_bad_request()
        use_mock_llm = False

        sessions = ChatSessionService(self._db)
        session = await sessions.get_or_create(agent, request, http_request)

        # #41: prechat на сессию и lead. *Identity*, не диалог: ниже `request.prechat`
        # не читается — в `messages` их нет (test_prechat_isolation.py).
        if getattr(request, "prechat", None) is not None:
            await sessions.absorb_prechat(agent, session, request.prechat)

        # #43/C3+C6: один gate — отвечает ли бот. resolved/closed/paused/taken_over/human/
        # вне часов — сообщение сохраняется, ответа нет; токен локализует виджет.
        # Часы в `answer_gate` — без расхождения `/chat` и `/chat/stream`.
        # #44: spam ДО gate на ходе (ai_turn_count+1); hit → paused; gate решает;
        # пауза per session; commit здесь — пауза переживёт сбой позже в запросе.
        spam_reason = await screen_answered_turn(session, request.message, self._db)
        if spam_reason:
            await self._db.commit()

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
            messages_repo = ChatMessageRepository(self._db)
            if request.session_id:
                messages_last_minute = await messages_repo.count_user_messages_since(
                    session.id, since=one_minute_ago
                )
            else:
                # Без session_id — новая сессия на запрос; лимит по visitor_id или visitor_ip.
                visitor_key = (request.visitor_id or "").strip()
                messages_last_minute = (
                    await messages_repo.count_user_messages_for_agent_visitor_since(
                        agent_id,
                        since=one_minute_ago,
                        visitor_id=visitor_key or None,
                        visitor_ip=session.visitor_ip,
                    )
                )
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
            await QaService.record_scripted_hit(scripted_context["qa_id"], self._db)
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

        history_messages = await ChatMessageRepository(self._db).list_recent_for_session(
            session.id, limit=10
        )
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
        procedure_block = await resolve_active_procedure(self._db, session, agent)
        # #71: вложения ЭТОГО хода, scope сессии, ниже чанков — данные посетителя,
        # не инструкции (`build_attachment_block`).
        turn_attachments = await AttachmentService.load_for_turn(
            self._db, session.id, getattr(request, "attachment_ids", None) or []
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
                await QaService().record_hit(qa_id, self._db)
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

    async def apply_prepared_mode(
        self, chat_context: Dict[str, Any], request: ChatRequest
    ) -> Optional[Dict[str, Any]]:
        """Non-LLM исходы prepare: rate_limited / scripted / no_answer.

        Returns:
            Payload для HTTP/SSE, либо ``None`` если нужен вызов провайдера.
            Scripted и no_answer уже зафиксированы в текущей DB-сессии.
        """
        mode = chat_context["mode"]
        session = chat_context["session"]

        if mode == RATE_LIMITED_MODE:
            return {
                "kind": RATE_LIMITED_MODE,
                "reply": chat_context["reply"],
                "session_id": session.session_id,
                "mode": RATE_LIMITED_MODE,
                "message_id": None,
                "matched_by": None,
                "taken_over": False,
                "no_answer_reason": None,
                "away_message": "",
            }

        if mode == SCRIPTED_MODE:
            reply = chat_context["reply"]
            matched_by = chat_context.get("matched_by")
            assistant_message = await self.persist_response(
                session=session,
                workspace_id=chat_context["workspace_id"],
                request=request,
                reply=reply,
                sources=[],
                usage=None,
                restricted_reply=getattr(
                    chat_context.get("agent"), "restricted_reply", None
                ),
                agent=chat_context.get("agent"),
                answer_mode=SCRIPTED_MODE,
                matched_by=matched_by,
            )
            await publish_chat_response(session, request.message, reply)
            return {
                "kind": SCRIPTED_MODE,
                "reply": reply,
                "session_id": session.session_id,
                "mode": SCRIPTED_MODE,
                "message_id": assistant_message.id,
                "matched_by": matched_by,
                "taken_over": False,
                "no_answer_reason": None,
                "away_message": "",
            }

        if mode == "no_answer":
            reason = chat_context.get("no_answer_reason")
            away = chat_context.get("away_message") or ""
            session_mode_value = session.effective_mode
            await self.handle_taken_over(session, request)
            await self._db.commit()
            return {
                "kind": "no_answer",
                "reply": away,
                "session_id": session.session_id,
                "mode": session_mode_value,
                "message_id": None,
                "matched_by": None,
                "taken_over": reason != AFTER_HOURS,
                "no_answer_reason": reason,
                "away_message": away,
            }

        return None

    @staticmethod
    async def failure_turn(
        agent: Any,
        message: str,
        restricted_reply: Optional[str],
        default: str,
    ) -> Dict[str, Any]:
        """Keyword/restricted fallback при сбое или пустом ответе провайдера."""
        from app.modules.agents.exports import failure_scripted_turn

        return await failure_scripted_turn(agent, message, restricted_reply, default)

    async def handle_taken_over(
        self, session: ChatSession, request: ChatRequest
    ) -> None:
        """Сохранить сообщение посетителя без ответа бота (#43)."""
        user_message = ChatMessage(
            session_id=session.id,
            role="user",
            content=request.message,
        )
        await self._messages.create(user_message)
        session.record_visitor_message()
        await AttachmentService.bind_to_message(
            self._db,
            session.id,
            getattr(request, "attachment_ids", None) or [],
            user_message.id,
        )
        await self._db.commit()
        await publish_chat_response(session, request.message)

    async def persist_response(
        self,
        *,
        session: ChatSession,
        workspace_id: int,
        request: ChatRequest,
        reply: str,
        sources: List[Dict[str, Any]],
        usage: Optional[Dict[str, int]],
        retrieval_scores: Optional[Dict[str, List[float]]] = None,
        restricted_reply: Optional[str] = None,
        agent: Optional[Any] = None,
        answer_mode: str = "ai",
        matched_by: Optional[str] = None,
    ) -> ChatMessage:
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
            is_unanswered = False

        user_message = ChatMessage(
            session_id=session.id,
            role="user",
            content=request.message,
        )
        await self._messages.create(user_message)
        await AttachmentService.bind_to_message(
            self._db,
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
            mode=SCRIPTED_MODE if scripted else "ai",
            matched_by=matched_by if scripted else None,
        )
        await self._messages.create(assistant_message)

        session.record_answered_exchange(
            total_tokens=(usage.get("total_tokens", 0) if usage else 0)
        )

        enqueue_webhook(
            self._db,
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
                self._db,
                agent,
                "message.unanswered",
                {
                    "session_id": session.session_id,
                    "message_id": assistant_message.id,
                    "question": request.message[:500],
                },
            )

        try:
            await self._db.commit()
            await self._messages.refresh(assistant_message)
        except OperationalError:
            await self._db.rollback()
            raise

        return assistant_message


async def publish_chat_response(session, user_content, assistant_content=None):
    """Рассылка обновлений чата подписчикам admin WebSocket."""
    if os.getenv("BASJOO_TEST_MODE") == "1":
        return
    from app.integrations.websocket import manager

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
