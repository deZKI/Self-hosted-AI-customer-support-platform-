"""Задача #43 — передача оператору: reply без takeover, release, resolve, reopen.

Контракт C3 (от него все assert'ы ниже):

    should_ai_answer(session) == True только если
        session.status == "active" И session.mode == "ai".

`resolved` намеренно НЕ `closed`: закрытие оператором и таймаут неактивности —
разные состояния, в списке сессий их нужно различать. `closed` — старое значение,
старая строка должна продолжать отображаться.

Assert'ы чата идут через реальный `prepare_chat_request` (единый гейт `/chat` и
`/chat/stream`) и проверяют сохранённые строки: регресс гейта виден как «бот
ответил», а не как падение unit-теста хелпера.
"""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

import app.core.database as database
from app.modules.agents.models import Agent
from app.modules.chat.models import (
    ChatMessage,
    ChatSession,
)
from app.modules.workspaces.models import (
    Workspace,
    WorkspaceQuota,
)
from app.modules.chat.models.session import should_ai_answer
from tests.qa_fakes import fake_qa_index, make_http_request

# ---------------------------------------------------------------- вспомогательные


async def _prepare(agent_id: str, session_public_id: str, message: str, visitor_id: str = "v1"):
    """Прогоняет реальный гейт так же, как оба chat-эндпоинта."""
    from app.modules.chat.exports.services import ChatService
    from app.modules.chat.schemas import ChatRequest
    request = ChatRequest(
        agent_id=agent_id,
        message=message,
        session_id=session_public_id,
        visitor_id=visitor_id,
        params={},
    )
    async with database.AsyncSessionLocal() as db:
        return await ChatService(db).prepare_request(request, make_http_request())


async def _chat(public_client, agent_id: str, session_public_id: str, message: str, visitor_id: str = "v1"):
    """Полный ход посетителя через `POST /api/v1/chat` (LLM замокан).

    Нужен, когда важна *персистентность*: гейт в `prepare_chat_request`, а
    сообщение посетителя пишет no-answer путь эндпоинта — только реальный
    запрос доказывает, что ничего не потерялось.
    """
    return await public_client.post(
        "/api/v1/chat",
        json={
            "agent_id": agent_id,
            "message": message,
            "session_id": session_public_id,
            "visitor_id": visitor_id,
        },
    )


async def _seed_session(agent_id: str, public_id: str, **kwargs) -> str:
    """Вставляет сессию напрямую и возвращает id в БД."""
    async with database.AsyncSessionLocal() as db:
        row = ChatSession(
            agent_id=agent_id,
            session_id=public_id,
            visitor_id=kwargs.pop("visitor_id", "v1"),
            **kwargs,
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row.id


async def _session_by_public_id(public_id: str) -> ChatSession:
    async with database.AsyncSessionLocal() as db:
        row = await db.scalar(
            select(ChatSession)
            .where(ChatSession.session_id == public_id)
            .order_by(ChatSession.created_at.desc(), ChatSession.id.desc())
        )
        assert row is not None, f"session {public_id} should exist"
        return row


async def _assistant_message_count(session_db_id: str) -> int:
    async with database.AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(ChatMessage).where(
                    ChatMessage.session_id == session_db_id,
                    ChatMessage.role == "assistant",
                )
            )
        ).scalars().all()
        return len(rows)


def _sse_events(body: str) -> list[tuple[str, dict]]:
    """Разбирает тело SSE на пары `(event_name, payload)`."""
    events: list[tuple[str, dict]] = []
    name = ""
    for line in body.splitlines():
        if line.startswith("event:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            raw = line.split(":", 1)[1].strip()
            try:
                events.append((name, json.loads(raw)))
            except json.JSONDecodeError:
                events.append((name, {"raw": raw}))
    return events

def _sse_done(body: str) -> dict:
    """Единственный payload `done` в стриминговом ходе."""
    done = [payload for name, payload in _sse_events(body) if name == "done"]
    assert len(done) == 1, f"expected exactly one done event, got {done}"
    return done[0]

async def _message_contents(session_db_id: str) -> list[str]:
    async with database.AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(ChatMessage)
                .where(ChatMessage.session_id == session_db_id)
                .order_by(ChatMessage.id.asc())
            )
        ).scalars().all()
        return [row.content for row in rows]


async def _set_agent(agent_id: str, **fields) -> None:
    """Патчит агента в БД напрямую: тесты про гейт, не про edit API."""
    async with database.AsyncSessionLocal() as db:
        agent = await db.scalar(select(Agent).where(Agent.id == agent_id))
        assert agent is not None
        for key, value in fields.items():
            setattr(agent, key, value)
        await db.commit()


# Фиксированный момент, чтобы assert'ы не зависели от wall clock:
# пн 2024-03-04 01:30 Shanghai = вс 2024-03-03 17:30 UTC.
FROZEN_NOW = datetime(2024, 3, 4, 1, 30, tzinfo=ZoneInfo("Asia/Shanghai"))

# Окно «закрыто» на FROZEN_NOW: тот же час, но во вторник (weekday 1),
# пока FROZEN_NOW — понедельник 01:30 Shanghai.
CLOSED_WINDOW = {
    "timezone": "Asia/Shanghai",
    "schedule": [{"day": 1, "start": 60, "end": 120}],
}


# ------------------------------------------- 1. reply — не takeover


@pytest.mark.asyncio
async def test_reply_without_takeover_mutes_the_bot_until_release(
    client, public_client, default_agent_id, fake_qa_index
):
    """Проверка 1: reply → visitor message persisted, NO assistant message.

    `status` must stay `active` (reply is not a takeover) while `mode` becomes
    `human`, and only `release` makes `should_ai_answer` true again.
    """
    public_id = "sess_reply_no_takeover"
    session_db_id = await _seed_session(default_agent_id, public_id)

    reply = await client.post(
        f"/api/v1/admin/sessions/{session_db_id}/reply",
        json={"message": "人工回复：我来看一下。"},
    )
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["message_id"]
    assert body["session"]["status"] == "active", "reply must not change status"
    assert body["session"]["mode"] == "human"
    assert body["session"]["human_replied_at"], "first human message stamps the time"

    session = await _session_by_public_id(public_id)
    assert session.status == "active"
    assert session.mode == "human"
    assert should_ai_answer(session) is False

    # Посетитель пишет — сообщение в БД, бот молчит.
    visitor_turn = await _chat(
        public_client, default_agent_id, public_id, "访客在人工回复之后的消息。"
    )
    assert visitor_turn.status_code == 200, visitor_turn.text
    assert visitor_turn.json()["taken_over"] is True
    assert visitor_turn.json()["reply"] == "", "the bot answers nothing"
    assert visitor_turn.json()["mode"] == "human"
    assert visitor_turn.json()["no_answer_reason"] == "human"

    contents = await _message_contents(session_db_id)
    assert "访客在人工回复之后的消息。" in contents, "the visitor message is persisted"
    assert await _assistant_message_count(session_db_id) == 1, (
        "only the operator's reply is an assistant message; the bot produced none"
    )

    # Release → гейт снова открыт.
    released = await client.post(f"/api/v1/admin/sessions/{session_db_id}/release")
    assert released.status_code == 200, released.text
    assert released.json()["session"]["mode"] == "ai"
    assert released.json()["session"]["status"] == "active"

    session = await _session_by_public_id(public_id)
    assert should_ai_answer(session) is True

    after = await _prepare(default_agent_id, public_id, "继续由 AI 回答。")
    assert "messages" in after, "the bot answers again after release"


@pytest.mark.asyncio
async def test_stream_gate_silences_every_no_answer_state(
    client, public_client, default_agent_id, fake_qa_index
):
    """Контракт: `/chat/stream` тоже уважает гейт.

    `/chat` выше; здесь SSE: в `done` обязательны `mode` и машиночитаемая причина
    для виджета.

    `closed` в списке намеренно нет: строка *retired*, не «заглушена» —
    `get_or_create_chat_session` её пропускает, посетитель получает новую active,
    бот отвечает. Рендер closed в админке — `test_existing_closed_rows_keep_rendering`;
    retirement — отдельный тест ниже.
    """
    public_id = "sess_stream_gate"
    session_db_id = await _seed_session(default_agent_id, public_id)

    # `active` + `ai` — нормальный ответ, базовая линия для stream.
    ok = await public_client.post(
        "/api/v1/chat/stream",
        json={
            "agent_id": default_agent_id,
            "message": "正常提问。",
            "session_id": public_id,
            "visitor_id": "v1",
        },
    )
    assert ok.status_code == 200, ok.text
    assert _sse_done(ok.text)["mode"] == "ai"

    for state in ("taken_over", "resolved", "paused"):
        async with database.AsyncSessionLocal() as db:
            row = await db.get(ChatSession, session_db_id)
            row.status = state
            row.mode = "human" if state == "taken_over" else "ai"
            await db.commit()

        response = await public_client.post(
            "/api/v1/chat/stream",
            json={
                "agent_id": default_agent_id,
                "message": f"在 {state} 状态下提问。",
                "session_id": public_id,
                "visitor_id": "v1",
            },
        )
        assert response.status_code == 200, response.text
        events = _sse_events(response.text)
        assert [payload for name, payload in events if name == "content"] == [], (
            f"{state}: the bot must answer nothing"
        )
        done = _sse_done(response.text)
        assert done["taken_over"] is True, state
        # `no_answer_reason` — токен status, блокирующего ответ; «human» только
        # для голого `mode="human"` без особого status.
        assert done["no_answer_reason"] == state

    # Каждое сообщение посетителя сохранено, хотя ответа не было.
    contents = await _message_contents(session_db_id)
    for state in ("taken_over", "resolved", "paused"):
        assert f"在 {state} 状态下提问。" in contents, state

@pytest.mark.asyncio
async def test_a_closed_session_is_retired_rather_than_muted(
    client, public_client, default_agent_id, fake_qa_index
):
    """Строка `closed` — таймаут неактивности, это *retired*.

    `get_or_create_chat_session` отфильтровывает `closed` → новая active, бот
    отвечает. Вечное mute для retired выходит за рамки #43.
    """
    public_id = "sess_retired"
    session_db_id = await _seed_session(default_agent_id, public_id, status="closed")

    response = await public_client.post(
        "/api/v1/chat/stream",
        json={
            "agent_id": default_agent_id,
            "message": "会话超时后再次提问。",
            "session_id": public_id,
            "visitor_id": "v1",
        },
    )
    assert response.status_code == 200, response.text
    assert [payload for name, payload in _sse_events(response.text) if name == "content"], (
        "a retired session must not silence the bot"
    )

    async with database.AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(ChatSession)
                .where(ChatSession.session_id == public_id)
                .order_by(ChatSession.created_at.asc())
            )
        ).scalars().all()

    assert len(rows) == 2, "a fresh row is minted next to the retired one"
    assert rows[0].id == session_db_id
    assert rows[0].status == "closed", "the old row is untouched"
    assert rows[1].status == "active"
    assert rows[1].id != session_db_id

# ------------------------------------------- 2. посетитель снова к AI


@pytest.mark.asyncio
async def test_release_lets_the_visitor_talk_to_the_bot_again(
    client, public_client, default_agent_id, fake_qa_index
):
    """Проверка 2: after `release`, a visitor message produces an assistant answer."""
    public_id = "sess_release_returns_to_ai"
    session_db_id = await _seed_session(
        default_agent_id, public_id, status="active", mode="human"
    )

    blocked = await _chat(public_client, default_agent_id, public_id, "还在人工吗？")
    assert blocked.status_code == 200, blocked.text
    assert blocked.json()["taken_over"] is True
    assert await _assistant_message_count(session_db_id) == 0

    released = await client.post(f"/api/v1/admin/sessions/{session_db_id}/release")
    assert released.status_code == 200, released.text

    allowed = await _chat(public_client, default_agent_id, public_id, "现在可以问 AI 了吗？")
    assert allowed.status_code == 200, allowed.text
    payload = allowed.json()
    assert payload["taken_over"] is False
    assert payload["reply"], "the bot answers again after release"
    assert await _assistant_message_count(session_db_id) == 1


# ------------------------------------------- 3/4. resolved vs closed


@pytest.mark.asyncio
async def test_resolved_is_distinct_from_a_timeout_closed_row(client, default_agent_id):
    """Проверка 3: both rows list, with different `status`; resolved still lists."""
    resolved_public = "sess_operator_resolved"
    closed_public = "sess_timeout_closed"

    resolved_id = await _seed_session(default_agent_id, resolved_public)
    await _seed_session(default_agent_id, closed_public, status="closed")

    resolved = await client.post(f"/api/v1/admin/sessions/{resolved_id}/resolve")
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["session"]["status"] == "resolved"

    listing = await client.get("/api/v1/admin/sessions?skip=0&limit=50")
    assert listing.status_code == 200, listing.text
    by_public_id = {item["session_id"]: item for item in listing.json()["items"]}

    assert by_public_id[resolved_public]["status"] == "resolved"
    assert by_public_id[closed_public]["status"] == "closed"
    assert (
        by_public_id[resolved_public]["status"]
        != by_public_id[closed_public]["status"]
    ), "a resolve and a timeout close must be distinguishable in the list"

    # Resolved фильтруется, как прежние статусы.
    filtered = await client.get("/api/v1/admin/sessions?status=resolved")
    assert filtered.status_code == 200, filtered.text
    assert [item["session_id"] for item in filtered.json()["items"]] == [resolved_public]


@pytest.mark.asyncio
async def test_existing_closed_rows_keep_rendering(client, default_agent_id):
    """Проверка 4: старая `closed` в списке без 500."""
    closed_public = "sess_legacy_closed_row"
    await _seed_session(default_agent_id, closed_public, status="closed")

    listing = await client.get("/api/v1/admin/sessions?skip=0&limit=50")
    assert listing.status_code == 200, listing.text

    matched = [
        item for item in listing.json()["items"] if item["session_id"] == closed_public
    ]
    assert len(matched) == 1, "an old closed row must still render"
    assert matched[0]["status"] == "closed"
    assert matched[0]["mode"] == "ai", "a legacy row with no mode reads as ai"


@pytest.mark.asyncio
async def test_resolve_then_reopen_restores_the_answer_gate(client, default_agent_id):
    """Маршрут reopen — документированная отмена resolve."""
    public_id = "sess_resolve_then_reopen"
    session_db_id = await _seed_session(default_agent_id, public_id)

    resolved = await client.post(f"/api/v1/admin/sessions/{session_db_id}/resolve")
    assert resolved.status_code == 200

    blocked = await _prepare(default_agent_id, public_id, "解决之后还能问吗？")
    assert blocked["no_answer_reason"] == "resolved"
    assert "messages" not in blocked, "the bot must not build a prompt"

    reopened = await client.post(f"/api/v1/admin/sessions/{session_db_id}/reopen")
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["session"]["status"] == "active"
    assert reopened.json()["session"]["mode"] == "ai"

    allowed = await _prepare(default_agent_id, public_id, "重新打开之后的问题。")
    assert allowed.get("messages")


@pytest.mark.asyncio
async def test_takeover_sets_human_mode_and_send_no_longer_requires_it(
    client, default_agent_id
):
    """Takeover → `mode="human"`; `send` отвечает на один вопрос без takeover."""
    public_id = "sess_takeover_sets_mode"
    session_db_id = await _seed_session(default_agent_id, public_id)

    takeover = await client.post(f"/api/v1/admin/sessions/{session_db_id}/takeover")
    assert takeover.status_code == 200, takeover.text
    assert takeover.json()["session"]["status"] == "taken_over"
    assert takeover.json()["session"]["mode"] == "human"

    # `send` сохраняет маршрут и форму ответа; работает на обычной active без takeover.
    fresh_public = "sess_send_without_takeover"
    fresh_id = await _seed_session(default_agent_id, fresh_public)

    sent = await client.post(
        "/api/v1/admin/sessions/send",
        json={"session_id": fresh_id, "content": "只回答这一个问题。"},
    )
    assert sent.status_code == 200, sent.text
    assert sent.json()["success"] is True

    session = await _session_by_public_id(fresh_public)
    assert session.status == "active", "send must not take the session over"
    assert session.mode == "human"


# ------------------------------------------- эскалация со стороны посетителя


@pytest.mark.asyncio
async def test_visitor_escalation_sets_human_mode_and_records_a_system_message(
    client, public_client, default_agent_id
):
    """`/chat/escalate` заглушает бота и оставляет след в транскрипте."""
    public_id = "sess_visitor_escalates"
    session_db_id = await _seed_session(default_agent_id, public_id, visitor_id="visitor_abc")

    response = await public_client.post(
        "/api/v1/chat/escalate",
        json={
            "agent_id": default_agent_id,
            "session_id": public_id,
            "visitor_id": "visitor_abc",
            "reason": "想要人工开发票",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "human"
    assert body["status"] == "active", "escalating is not a status change"

    async with database.AsyncSessionLocal() as db:
        system_messages = (
            await db.execute(
                select(ChatMessage).where(
                    ChatMessage.session_id == session_db_id,
                    ChatMessage.role == "system",
                )
            )
        ).scalars().all()
    assert [message.content for message in system_messages] == [
        "escalated: 想要人工开发票"
    ]

    blocked = await _prepare(default_agent_id, public_id, "转人工之后的第一句。", "visitor_abc")
    assert blocked["no_answer_reason"] == "human"
    assert "messages" not in blocked, "the bot must not build a prompt"


@pytest.mark.asyncio
async def test_visitor_release_route_returns_the_session_to_ai(
    public_client, default_agent_id
):
    """Публичный маршрут виджета *Continue with AI* с проверкой владельца."""
    public_id = "sess_visitor_releases"
    await _seed_session(
        default_agent_id, public_id, visitor_id="visitor_rel", mode="human"
    )

    response = await public_client.post(
        "/api/v1/chat/release",
        json={
            "agent_id": default_agent_id,
            "session_id": public_id,
            "visitor_id": "visitor_rel",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "ai"

    session = await _session_by_public_id(public_id)
    assert should_ai_answer(session) is True


# ------------------------------------------- C6. business hours и гейт ответа

def _pin_clock(monkeypatch, moment=FROZEN_NOW):
    """Фиксируем *когда* думает гейт, без stub'а самого гейта.

    Заморожены только часы: `answer_gate` зовёт реальный `is_online` — сломанный
    парсер расписания или проводка видны здесь, а не маскируются patch'ем.
    """
    import app.modules.chat.services.chat as chat_service
    from app.modules.agents.business_hours import is_online as real_is_online

    monkeypatch.setattr(
        chat_service,
        "is_online",
        lambda agent, now=None: real_is_online(agent, moment),
    )


@pytest.mark.asyncio
async def test_a_closed_window_stores_the_message_and_answers_nothing(
    public_client, default_agent_id, fake_qa_index, monkeypatch
):
    """(a) `active`/`ai` + закрытое расписание → сообщение в БД, без assistant.

    Раньше business hours были мёртвой настройкой — бот отвечал всё равно.
    Реальный `/chat`: регресс «бот ответил» ловится здесь.
    """
    _pin_clock(monkeypatch)
    await _set_agent(default_agent_id, business_hours=CLOSED_WINDOW, away_message=None)

    public_id = "sess_after_hours_closed"
    session_db_id = await _seed_session(default_agent_id, public_id)

    response = await _chat(public_client, default_agent_id, public_id, "下班时间提问。")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["reply"] == "", "no away copy configured, so no reply at all"
    assert payload["no_answer_reason"] == "after_hours"
    assert payload["mode"] == "ai", "the mode is unchanged: the session is still AI"
    assert payload["taken_over"] is False, "a closed schedule is not a handoff"

    contents = await _message_contents(session_db_id)
    assert "下班时间提问。" in contents, "the visitor message is still persisted"
    assert await _assistant_message_count(session_db_id) == 0, (
        "nobody answered, so no assistant row may be written"
    )


@pytest.mark.asyncio
async def test_b_away_message_reaches_the_stream_but_not_the_transcript(
    public_client, default_agent_id, fake_qa_index, monkeypatch
):
    """(b) Away copy виден посетителю в SSE, не строка assistant в транскрипте.

    Зачем `away_message`: посетитель видит текст, транскрипт не приписывает его человеку.
    """
    _pin_clock(monkeypatch)
    away_copy = "当前非服务时间，请留言，我们会在工作时间回复。"
    await _set_agent(
        default_agent_id, business_hours=CLOSED_WINDOW, away_message=away_copy
    )

    public_id = "sess_after_hours_away_copy"
    session_db_id = await _seed_session(default_agent_id, public_id)

    response = await public_client.post(
        "/api/v1/chat/stream",
        json={
            "agent_id": default_agent_id,
            "message": "非工作时间还能问吗？",
            "session_id": public_id,
            "visitor_id": "v1",
        },
    )
    assert response.status_code == 200, response.text

    content_events = [
        payload["content"]
        for name, payload in _sse_events(response.text)
        if name == "content"
    ]
    assert "".join(content_events) == away_copy, (
        "the away copy is the visitor-visible reply"
    )

    done = _sse_done(response.text)
    assert done["no_answer_reason"] == "after_hours"
    assert done["mode"] == "ai"
    assert done["taken_over"] is False
    assert done["message_id"] is None, "nothing was persisted as an assistant turn"

    contents = await _message_contents(session_db_id)
    assert "非工作时间还能问吗？" in contents, "the visitor message is still persisted"
    assert away_copy not in contents, (
        "the away copy must NOT be stored as an assistant message"
    )
    assert await _assistant_message_count(session_db_id) == 0


@pytest.mark.asyncio
async def test_c_an_open_window_still_answers(
    public_client, default_agent_id, fake_qa_index
):
    """(c) Гейт не «всегда выключен»: при открытом окне бот отвечает.

    Окно по реальным часам в фиксированной TZ, не pinned — проверка живого ответа.
    """
    now_local = datetime.now(ZoneInfo("Asia/Shanghai"))
    minutes_now = now_local.hour * 60 + now_local.minute
    # Окно в минутах от понедельника 00:00, чтобы диапазон через полночь/воскресенье
    # попадал на правильный weekday. +/- 30 минут от now против флейка.
    week_abs_now = now_local.weekday() * 24 * 60 + minutes_now
    opens_at = (week_abs_now - 30) % (7 * 24 * 60)
    closes_at = (week_abs_now + 30) % (7 * 24 * 60)
    await _set_agent(
        default_agent_id,
        business_hours={
            "timezone": "Asia/Shanghai",
            "schedule": [
                {
                    "day": opens_at // (24 * 60),
                    "start": opens_at % (24 * 60),
                    # `end <= start` — через полночь; полночь как конец дня.
                    "end": (closes_at % (24 * 60)) or 24 * 60,
                }
            ],
        },
        away_message="不该出现的留言。",
    )

    public_id = "sess_business_hours_open"
    session_db_id = await _seed_session(default_agent_id, public_id)

    response = await _chat(public_client, default_agent_id, public_id, "工作时间提问。")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["taken_over"] is False
    assert payload["no_answer_reason"] is None, "the bot answered, so there is no reason"
    assert payload["reply"], "an open window must produce a normal answer"
    assert await _assistant_message_count(session_db_id) == 1


@pytest.mark.asyncio
async def test_d_no_business_hours_config_still_answers(
    public_client, default_agent_id, fake_qa_index
):
    """(d) Нет конфига = всегда online, как до появления гейта."""
    await _set_agent(default_agent_id, business_hours=None, away_message=None)

    public_id = "sess_business_hours_unset"
    session_db_id = await _seed_session(default_agent_id, public_id)

    response = await _chat(public_client, default_agent_id, public_id, "没有配置营业时间。")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["taken_over"] is False
    assert payload["no_answer_reason"] is None
    assert payload["reply"]
    assert await _assistant_message_count(session_db_id) == 1


@pytest.mark.asyncio
async def test_a_resolved_row_still_lists_after_it_receives_a_message(
    client, public_client, default_agent_id, fake_qa_index
):
    """Resolved-сессия с новым сообщением молчит И остаётся в списке.

    Молчание — C3; список нужен, чтобы оператор нашёл диалог после.
    """
    public_id = "sess_resolved_then_message"
    session_db_id = await _seed_session(default_agent_id, public_id)

    resolved = await client.post(f"/api/v1/admin/sessions/{session_db_id}/resolve")
    assert resolved.status_code == 200, resolved.text

    turn = await _chat(public_client, default_agent_id, public_id, "解决之后又问了一句。")
    assert turn.status_code == 200, turn.text
    assert turn.json()["no_answer_reason"] == "resolved"
    assert turn.json()["reply"] == ""
    assert await _assistant_message_count(session_db_id) == 0

    listing = await client.get("/api/v1/admin/sessions?skip=0&limit=50")
    assert listing.status_code == 200, listing.text
    matched = [
        item for item in listing.json()["items"] if item["session_id"] == public_id
    ]
    assert len(matched) == 1, "a resolved row must remain visible after it gets a message"
    assert matched[0]["status"] == "resolved"
    assert matched[0]["last_message"] == "解决之后又问了一句。"


# ------------------------------------------- 9. отказы


async def _foreign_workspace_agent() -> tuple[str, str]:
    """Второй workspace со своим агентом и сессией."""
    async with database.AsyncSessionLocal() as db:
        workspace = Workspace(name="Other Workspace", owner_email="other@example.com")
        db.add(workspace)
        await db.flush()
        db.add(WorkspaceQuota(workspace_id=workspace.id))
        agent = Agent(
            workspace_id=workspace.id,
            name="Foreign Agent",
            model="deepseek-v4-flash",
            api_base="https://api.deepseek.com/v1",
            provider_type="deepseek",
        )
        db.add(agent)
        await db.flush()
        session = ChatSession(
            agent_id=agent.id, session_id="sess_foreign_workspace", visitor_id="v_foreign"
        )
        db.add(session)
        await db.commit()
        await db.refresh(session)
        return agent.id, session.id


@pytest.mark.asyncio
async def test_handoff_actions_404_on_another_workspaces_session(client):
    """Проверка 9: reply/release/resolve on a foreign session answer 404."""
    _agent_id, foreign_session_id = await _foreign_workspace_agent()

    reply = await client.post(
        f"/api/v1/admin/sessions/{foreign_session_id}/reply",
        json={"message": "跨工作区"},
    )
    assert reply.status_code == 404, reply.text

    release = await client.post(f"/api/v1/admin/sessions/{foreign_session_id}/release")
    assert release.status_code == 404, release.text

    resolve = await client.post(f"/api/v1/admin/sessions/{foreign_session_id}/resolve")
    assert resolve.status_code == 404, resolve.text

    reopen = await client.post(f"/api/v1/admin/sessions/{foreign_session_id}/reopen")
    assert reopen.status_code == 404, reopen.text

    sent = await client.post(
        "/api/v1/admin/sessions/send",
        json={"session_id": foreign_session_id, "content": "跨工作区"},
    )
    assert sent.status_code == 404, sent.text

    # `takeover` по-прежнему 403 («Agent not in your workspace») — маршрут старый,
    # добавился только `mode="human"`.
    takeover = await client.post(
        f"/api/v1/admin/sessions/{foreign_session_id}/takeover"
    )
    assert takeover.status_code == 403, takeover.text

    # Сессию не трогали.
    async with database.AsyncSessionLocal() as db:
        row = await db.scalar(
            select(ChatSession).where(ChatSession.id == foreign_session_id)
        )
        assert row.status == "active"
        assert row.mode == "ai"


@pytest.mark.asyncio
async def test_escalate_404s_on_a_foreign_or_unknown_visitor(
    public_client, default_agent_id
):
    """Проверка 9: a foreign `visitor_id` answers the same 404 as an unknown session."""
    public_id = "sess_escalate_owner_check"
    await _seed_session(default_agent_id, public_id, visitor_id="visitor_owner")

    foreign_visitor = await public_client.post(
        "/api/v1/chat/escalate",
        json={
            "agent_id": default_agent_id,
            "session_id": public_id,
            "visitor_id": "visitor_someone_else",
            "reason": "劫持",
        },
    )
    assert foreign_visitor.status_code == 404, foreign_visitor.text
    assert foreign_visitor.json()["detail"] == "Session not found"

    unknown_session = await public_client.post(
        "/api/v1/chat/escalate",
        json={
            "agent_id": default_agent_id,
            "session_id": "sess_does_not_exist",
            "visitor_id": "visitor_owner",
            "reason": "不存在",
        },
    )
    assert unknown_session.status_code == 404, unknown_session.text
    assert unknown_session.json()["detail"] == "Session not found"

    # Отклонённые попытки ничего не эскалировали.
    async with database.AsyncSessionLocal() as db:
        row = await db.scalar(
            select(ChatSession).where(ChatSession.session_id == public_id)
        )
        assert row.mode == "ai"


@pytest.mark.asyncio
async def test_reply_rejects_an_empty_message(client, default_agent_id):
    public_id = "sess_reply_empty"
    session_db_id = await _seed_session(default_agent_id, public_id)

    response = await client.post(
        f"/api/v1/admin/sessions/{session_db_id}/reply", json={"message": "   "}
    )
    assert response.status_code == 400, response.text


@pytest.mark.asyncio
async def test_reply_404s_on_an_unknown_session(client):
    response = await client.post(
        "/api/v1/admin/sessions/sess_missing/reply", json={"message": "hi"}
    )
    assert response.status_code == 404, response.text


# ------------------------------------------- round-trip настроек handoff


@pytest.mark.asyncio
async def test_agent_payload_round_trips_the_handoff_settings(client):
    """Консоль редактирует поля — они возвращаются из API.

    #64: `escalation_rules` снят — PUT с ним игнорируется (200), поля нет в payload.
    """
    agent_response = await client.get("/api/v1/agent:default")
    agent_id = agent_response.json()["id"]

    business_hours = {
        "timezone": "Asia/Shanghai",
        "schedule": [{"day": 0, "start": 540, "end": 1080}],
    }
    updated = await client.put(
        f"/api/v1/agent?agent_id={agent_id}",
        json={
            "escalation_rules": "如果用户要求人工，请建议转人工。",
            "business_hours": business_hours,
            "away_message": "当前非服务时间。",
        },
    )
    assert updated.status_code == 200, updated.text
    payload = updated.json()
    assert "escalation_rules" not in payload, "the retired field must be gone"
    assert payload["business_hours"] == business_hours
    assert payload["away_message"] == "当前非服务时间。"
