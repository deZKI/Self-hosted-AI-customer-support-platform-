"""Кураторский Q&A и write-back revise-answer (#39).

Q&A принадлежит **KB**, не агенту: пара эмбеддится в свою collection `qa_<hex>`
моделью KB и переживает любых привязанных агентов. Маршруты write-back в области агента резолвят KB через
привязку `agents.kb_id` (`require_bound_kb`) и отвечают 409, если её нет.

Процедуры и fixed facts — в ``agents.router`` (принадлежат агенту).
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import parse_iso_datetime

from app.modules.auth.exports import (
    get_current_admin,
    require_admin_or_super_admin,
    require_chat_operator,
)
from app.modules.agents.exports import require_bound_kb
from app.modules.knowledge.entities import (
    QaItemPayload,
    UnansweredItem,
)
from app.modules.knowledge.schemas import (
    QaFromMessageResponse,
    QaImportRequest,
    QaImportResponse,
    QaItemCreateRequest,
    QaItemListResponse,
    QaItemUpdateRequest,
    QaMatchRequest,
    QaMatchResponse,
    ReviseAnswerRequest,
    ReviseAnswerResponse,
    UnansweredListResponse,
)
from app.core.database import get_db
from app.modules.users.exports import AdminUser
from app.modules.agents.exports import Agent
from app.modules.chat.exports import ChatSession
from app.modules.knowledge.models import KnowledgeBase, QaItem
from app.modules.knowledge.repositories import KnowledgeRepository, QaRepository
from app.modules.chat.exports import UNANSWERED_MIN_QUESTION_CHARS
from app.modules.knowledge.exports import (
    MIN_KEYWORD_LENGTH,
    match_for_kb,
    normalize,
)
from app.modules.chat.exports import (
    ChatMessageRepository,
    ChatSessionRepository,
)
from app.modules.knowledge.services.qa import QaService
from app.modules.knowledge.constants import MAX_QA_KEYWORDS, MAX_QA_KEYWORD_LENGTH
from app.modules.knowledge.deps import load_kb_in_workspace
from app.modules.agents.exports import AgentRepository

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["qa"])

# Правило #42: короче порога — не вопрос посетителя, в кураторскую пару не идёт.
MIN_QA_QUESTION_LENGTH = UNANSWERED_MIN_QUESTION_CHARS

# #60 — лимиты keyword-path на write. Нижняя граница — `MIN_KEYWORD_LENGTH`
# matcher'а: отказ при записи и «никогда не сматчится» не расходятся.

async def _load_qa_item(db: AsyncSession, kb_id: str, qa_id: str) -> QaItem:
    item = await QaRepository(db).get_in_kb(kb_id, qa_id)
    if not item:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Q&A item not found"
        )
    return item

def _validate_question(question: str) -> str:
    text = (question or "").strip()
    if len(text) < MIN_QA_QUESTION_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Question must be at least {MIN_QA_QUESTION_LENGTH} characters",
        )
    return text

def _validate_keywords(keywords: Optional[list[str]]) -> list[str]:
    """Нормализация, отказ, dedupe — write-time половина контракта #60.

    Тот же `normalize`, что и в `match()`. Пустая строка → отказ по длине, не тихий drop.
    Порядок при dedupe сохраняется для ответа admin API.
    """
    if not keywords:
        return []
    normalised: list[str] = []
    seen: set[str] = set()
    for raw in keywords:
        if not isinstance(raw, str):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"keyword_too_short: {raw}",
            )
        keyword = normalize(raw)
        if len(keyword) < MIN_KEYWORD_LENGTH:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"keyword_too_short: {raw.strip()}",
            )
        if len(keyword) > MAX_QA_KEYWORD_LENGTH:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"keyword_too_long: {keyword}",
            )
        if keyword in seen:
            continue
        seen.add(keyword)
        normalised.append(keyword)
        if len(normalised) > MAX_QA_KEYWORDS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"too_many_keywords: {len(normalised)} > {MAX_QA_KEYWORDS}"
                ),
            )
    return normalised

async def _sync_best_effort(item: QaItem, db: AsyncSession) -> None:
    """Сначала persist, потом индекс: сбой embed не должен потерять строку."""
    try:
        await QaService().sync_item(item, db)
        await db.commit()
        # sync пишет `embedding_hash`, `updated_at` — на сервере; refresh перед сериализацией.
        await db.refresh(item)
    except Exception as error:
        logger.warning("Q&A индексация пропущена для элемента %s: %s", item.id, error)
        await db.rollback()

async def _create_qa_item(
    db: AsyncSession,
    kb: KnowledgeBase,
    *,
    question: str,
    answer: str,
    keywords: Optional[list[str]] = None,
    source: str = "manual",
    source_message_id: Optional[int] = None,
) -> tuple[QaItem, bool]:
    """Вставка или обновление пары. Returns: ``(item, replaced)``.

    Уникальность `(kb_id, question)` — повтор вопроса правит ответ (idempotent revise-answer).
    `keywords` на обеих ветках; write-back из транскрипта передаёт `None`.
    """
    repo = QaRepository(db)
    existing = await repo.find_by_question(kb.id, question)
    if existing:
        existing.answer = answer
        existing.enabled = True
        existing.source = source
        if keywords is not None:
            existing.keywords = list(keywords)
        if source_message_id is not None:
            existing.source_message_id = source_message_id
        await db.commit()
        await db.refresh(existing)
        return existing, True

    if await QaService().max_items_reached(kb.workspace_id, db):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Q&A item limit reached",
        )

    item = QaItem(
        kb_id=kb.id,
        question=question,
        answer=answer,
        enabled=True,
        keywords=list(keywords) if keywords else None,
        source=source,
        source_message_id=source_message_id,
    )
    try:
        await repo.create_item(item)
        await db.commit()
    except IntegrityError as error:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Q&A item already exists",
        ) from error
    await db.refresh(item)
    return item, False

# --------------------------------------------------------------- KB-scoped Q&A

@router.get(
    "/knowledge-bases/{kb_id}/qa-items", response_model=QaItemListResponse
)
async def list_qa_items(
    kb_id: str,
    skip: int = 0,
    limit: int = 100,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Кураторские пары KB, сначала новые."""
    await load_kb_in_workspace(db, kb_id, current_user)
    repo = QaRepository(db)
    total = await repo.count_in_kb(kb_id)
    items = await repo.list_page(
        kb_id, skip=max(0, skip), limit=max(1, min(limit, 500))
    )
    return QaItemListResponse(
        items=[QaItemPayload.model_validate(item) for item in items],
        total=int(total or 0),
    )

@router.post(
    "/knowledge-bases/{kb_id}/qa-items",
    response_model=QaItemPayload,
    status_code=status.HTTP_201_CREATED,
)
async def create_qa_item(
    kb_id: str,
    payload: QaItemCreateRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Создать пару и сразу проиндексировать (без reindex всей KB)."""
    kb = await load_kb_in_workspace(db, kb_id, current_user)
    question = _validate_question(payload.question)
    keywords = _validate_keywords(payload.keywords)
    existing = await QaRepository(db).find_id_by_question(kb.id, question)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Q&A item already exists",
        )
    item, _ = await _create_qa_item(
        db, kb, question=question, answer=payload.answer, keywords=keywords
    )
    await _sync_best_effort(item, db)
    return QaItemPayload.model_validate(item)

@router.put(
    "/knowledge-bases/{kb_id}/qa-items/{qa_id}", response_model=QaItemPayload
)
async def update_qa_item(
    kb_id: str,
    qa_id: str,
    payload: QaItemUpdateRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Обновить пару; правка только ответа переиспользует вектор (совпадение hash)."""
    await load_kb_in_workspace(db, kb_id, current_user)
    item = await _load_qa_item(db, kb_id, qa_id)

    if payload.question is not None:
        question = payload.question.strip()
        clash = await QaRepository(db).find_clash_id(kb_id, question, item.id)
        if clash:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Q&A item already exists",
            )
        item.question = question
    if payload.answer is not None:
        item.answer = payload.answer.strip()
    if payload.enabled is not None:
        # Выключение удаляет точку в Qdrant; включение — re-embed.
        item.enabled = payload.enabled
    if payload.keywords is not None:
        # `[]` очищает триггеры; отсутствие поля — без изменений.
        item.keywords = _validate_keywords(payload.keywords) or None
    await db.commit()
    await db.refresh(item)
    await _sync_best_effort(item, db)
    return QaItemPayload.model_validate(item)

@router.delete("/knowledge-bases/{kb_id}/qa-items/{qa_id}")
async def delete_qa_item(
    kb_id: str,
    qa_id: str,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Удалить пару и точку вектора — в следующем промпте её нет."""
    await load_kb_in_workspace(db, kb_id, current_user)
    item = await _load_qa_item(db, kb_id, qa_id)
    qa_id_value = item.id
    kb_id_value = item.kb_id
    await QaService().delete_item(item, db)
    await QaRepository(db).delete_item(item)
    await db.commit()
    logger.info(
        "Удалён Q&A элемент %s из kb %s",
        qa_id_value,
        kb_id_value,
        extra={"event": "knowledge.qa.deleted", "kb_id": kb_id_value},
    )
    return {"deleted": True, "id": qa_id_value}

@router.post(
    "/knowledge-bases/{kb_id}/qa-items:match", response_model=QaMatchResponse
)
async def match_qa_items(
    kb_id: str,
    payload: QaMatchRequest,
    current_user: AdminUser = Depends(require_admin_or_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Что keyword-путь без LLM отдал бы на сообщение (#60).

    Read-only: один `SELECT`, без embed/Qdrant/провайдера; тот же `match_for_kb`, что в chat.
    Промах — `200` и `matched: null`, как в реальном outage.
    """
    await load_kb_in_workspace(db, kb_id, current_user)
    hit = await match_for_kb(db, kb_id, payload.message)
    if hit is None:
        return QaMatchResponse(matched=None, score=None, matched_keywords=[])
    # Полный payload на строке — читаем по id от matcher, только эта KB:
    # тестер не покажет пару из чужой базы.
    item = await QaRepository(db).get_in_kb(kb_id, hit.qa_id)
    if item is None:
        return QaMatchResponse(matched=None, score=None, matched_keywords=[])
    return QaMatchResponse(
        matched=QaItemPayload.model_validate(item),
        score=hit.score,
        matched_keywords=list(hit.matched),
    )

@router.post(
    "/knowledge-bases/{kb_id}/qa-items:import", response_model=QaImportResponse
)
async def import_qa_items(
    kb_id: str,
    payload: QaImportRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Массовый импорт; пустые строки и дубликаты пропускаются, не фатально."""
    kb = await load_kb_in_workspace(db, kb_id, current_user)
    created = 0
    skipped = 0
    for pair in payload.items:
        question = (pair.question or "").strip()
        answer = (pair.answer or "").strip()
        if not question or not answer:
            skipped += 1
            continue
        try:
            item, replaced = await _create_qa_item(
                db, kb, question=question, answer=answer
            )
        except HTTPException:
            # Квота или гонка на unique: строку пропускаем, уже записанные остаются.
            skipped += 1
            continue
        if replaced:
            skipped += 1
        else:
            created += 1
        await _sync_best_effort(item, db)
    return QaImportResponse(created=created, skipped=skipped)

# ------------------------------------------------------- transcript write-back

async def _agent_bound_kb(db: AsyncSession, agent: Agent) -> KnowledgeBase:
    """KB для write-back агента; 409 без привязки."""
    kb_id = require_bound_kb(agent)
    kb = await KnowledgeRepository(db).get_by_id(kb_id)
    if not kb:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Agent has no knowledge base bound. Bind one first.",
        )
    return kb

async def _load_session_for_admin(
    db: AsyncSession, session_id: str, current_user: AdminUser
) -> ChatSession:
    from app.modules.agents.exports import require_agent_for_admin
    from app.modules.chat.exports import ChatSessionService

    session = await ChatSessionService(db).resolve_admin(session_id)
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Session not found"
        )
    agent = await require_agent_for_admin(db, session.agent_id, current_user)
    return session, agent

@router.post(
    "/admin/sessions/{session_id}/revise-answer",
    response_model=ReviseAnswerResponse,
)
async def revise_answer(
    session_id: str,
    payload: ReviseAnswerRequest,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Превратить правку оператора в кураторскую пару на KB агента."""
    session, agent = await _load_session_for_admin(db, session_id, current_user)
    kb = await _agent_bound_kb(db, agent)

    last_user = await ChatMessageRepository(db).last_user_message(session.id)
    if not last_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Session has no user message to revise",
        )
    question = _validate_question(last_user.content)

    item, replaced = await _create_qa_item(
        db,
        kb,
        question=question,
        answer=payload.answer,
        source="revise",
        source_message_id=last_user.id,
    )
    await _sync_best_effort(item, db)
    return ReviseAnswerResponse(
        qa_item=QaItemPayload.model_validate(item), replaced=replaced
    )

@router.post(
    "/admin/qa/from-message/{message_id}", response_model=QaFromMessageResponse
)
async def qa_from_message(
    message_id: int,
    current_user: AdminUser = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Добавить в KB вопрос, породивший ответ ассистента.

    Вопрос — ближайшее раннее `role="user"` в той же сессии; ответ — content ассистента.
    """
    messages = ChatMessageRepository(db)
    message = await messages.get_by_id(message_id)
    if not message:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Message not found"
        )
    # #42: только assistant — курируемый ответ; user сохранил бы слова посетителя.
    if message.role != "assistant":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only an assistant message can be added to the Q&A index",
        )
    session, agent = await _load_session_for_admin(
        db, message.session_id, current_user
    )
    kb = await _agent_bound_kb(db, agent)

    question_row = await messages.preceding_user_message(
        message.session_id, message.id
    )
    if not question_row:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No preceding user message found",
        )

    question = _validate_question(question_row.content)
    answer = (message.content or "").strip()
    if not answer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Message has no answer text",
        )

    item, _ = await _create_qa_item(
        db,
        kb,
        question=question,
        answer=answer,
        source="unanswered",
        source_message_id=message.id,
    )
    await _sync_best_effort(item, db)
    return QaFromMessageResponse(qa_item=QaItemPayload.model_validate(item))

# --------------------------------------------------- unanswered triage (#42)

def _parse_since(since: Optional[str]) -> datetime:
    """ISO-8601 `since`, по умолчанию 30 суток назад; неверное значение — 400, не 500."""
    if not since:
        return datetime.now(timezone.utc) - timedelta(days=30)
    try:
        return parse_iso_datetime(since, field="since")
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(error),
        ) from error


@router.get("/admin/sessions/unanswered", response_model=UnansweredListResponse)
async def list_unanswered(
    since: Optional[str] = None,
    agent_id: Optional[str] = None,
    skip: int = 0,
    limit: int = Query(50, ge=1, le=200),
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Очередь триажа: ответы ассистента, которые не ответили по сути.

    `question` — сообщение посетителя (ближайший `role="user"`), как в `qa/from-message`,
    не текст ответа ассистента.
    """
    from app.modules.agents.exports import require_agent_for_admin

    if agent_id:
        await require_agent_for_admin(db, agent_id, current_user)
    cutoff = _parse_since(since)

    agent_ids = None
    if not agent_id:
        agents = AgentRepository(db)
        if current_user.role == "super_admin":
            if not current_user.workspace_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Current admin has no workspace assigned",
                )
            agent_ids = list(
                await agents.list_active_ids_in_workspace(int(current_user.workspace_id))
            )
        else:
            agent_ids = list(await agents.list_member_agent_ids(int(current_user.id)))

    rows, total = await ChatMessageRepository(db).list_unanswered(
        cutoff=cutoff,
        skip=skip,
        limit=limit,
        agent_id=agent_id,
        agent_ids=agent_ids,
    )

    items = [
        UnansweredItem(
            message_id=row.message_id,
            session_id=row.session_public_id,
            question=row.question or "",
            answer=row.answer or "",
            confidence=row.confidence,
            created_at=row.created_at,
            occurrences=int(row.occurrences or 1),
        )
        for row in rows
    ]
    return UnansweredListResponse(items=items, total=int(total or 0))


@router.post("/admin/sessions/unanswered/{message_id}:dismiss")
async def dismiss_unanswered(
    message_id: int,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Убрать строку из очереди триажа без удаления сообщения."""
    from app.modules.agents.exports import require_agent_for_admin

    message = await ChatMessageRepository(db).get_by_id(message_id)
    if not message or message.role != "assistant":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Message not found"
        )
    session = await ChatSessionRepository(db).get_by_id(message.session_id)
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Message not found"
        )
    # Чужой workspace — как 404: очередь не подтверждает существование чужого id.
    try:
        await require_agent_for_admin(db, session.agent_id, current_user)
    except HTTPException as error:
        if error.status_code in (status.HTTP_403_FORBIDDEN, status.HTTP_410_GONE):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Message not found"
            ) from error
        raise

    message.is_unanswered = False
    await db.commit()
    return {"dismissed": True}
