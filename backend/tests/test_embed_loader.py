"""Задача #40 — серверный install loader (embed.js).

Правило, которое фиксируют тесты:

    GET /api/v1/agents/{id}/embed.js — один `<script src>` JavaScript,
    одинаковый для всех посетителей на том же хосте, без `localhost` за прокси.

Origin из того же хелпера, что `/config:public` (побеждает forwarded host),
чтобы дашборд копировал URL с сервера, а не собирал в браузере.
"""

import json
import re

import pytest
from sqlalchemy import select

import app.core.database as database
from app.modules.agents.exports import router as endpoints_module
from app.core.config import settings
from app.modules.agents.exports import Agent
from tests.qa_fakes import fake_qa_index  # noqa: F401  (QA search без сети)

CONFIG_LITERAL = re.compile(
    r"window\.__BASJOO_CONFIG__\s*=\s*(\{.*?\})\s*;", re.DOTALL
)


async def _set_agent(agent_id: str, **fields) -> None:
    async with database.AsyncSessionLocal() as db:
        agent = await db.scalar(select(Agent).where(Agent.id == agent_id))
        assert agent is not None
        for key, value in fields.items():
            setattr(agent, key, value)
        await db.commit()


def _config_of(body: str) -> dict:
    """Достаёт запечённый литерал из тела ответа."""
    match = CONFIG_LITERAL.search(body)
    assert match, f"no __BASJOO_CONFIG__ literal in:\n{body[:400]}"
    return json.loads(match.group(1))


# --------------------------------------------------------- сам сниппет


@pytest.mark.asyncio
async def test_embed_js_is_one_script_tag_and_bakes_the_config(
    public_client, default_agent_id
):
    """Один `<script src>`: конфиг — литерал, не второй inline-блок."""
    await _set_agent(
        default_agent_id,
        allowed_widget_origins=["https://shop.example.com"],
        excluded_paths=["^/admin", "^/checkout$"],
        display_mode="bubble",
    )

    response = await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")
    assert response.status_code == 200, response.text

    body = response.text
    # Литерал присваивается один раз; бандл тоже читает global — count==2
    # сломает рабочий деплой, если считать чтения.
    assert (
        body.count("window.__BASJOO_CONFIG__ =") == 1
    ), "exactly one config literal"
    # Первый statement: виджет не стартует без config.
    assert body.startswith("window.__BASJOO_CONFIG__")
    # Без inline/data-* — только src у тега.
    assert "<script" not in body, "the loader must not emit HTML"

    config = _config_of(body)
    assert config["agent_id"] == default_agent_id
    assert config["allowed_domains"] == ["https://shop.example.com"]
    assert config["excluded_paths"] == ["^/admin", "^/checkout$"]


@pytest.mark.asyncio
async def test_embed_js_content_type_and_cache_control(public_client, default_agent_id):
    response = await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/javascript")
    cache_control = response.headers.get("cache-control", "")
    assert "max-age=300" in cache_control
    assert cache_control.startswith("public")


@pytest.mark.asyncio
async def test_embed_js_api_base_follows_the_forwarded_host_not_the_host_header(
    public_client, default_agent_id
):
    """Побеждает `X-Forwarded-Host`, не имя контейнера."""
    forwarded = await public_client.get(
        f"/api/v1/agents/{default_agent_id}/embed.js",
        headers={
            "X-Forwarded-Host": "shop.example.com",
            "X-Forwarded-Proto": "https",
        },
    )
    assert forwarded.status_code == 200, forwarded.text
    config = _config_of(forwarded.text)
    assert config["api_base"] == "https://shop.example.com"
    assert "localhost" not in forwarded.text

    # Без forward — Host запроса; у test client это `test`, не `localhost`.
    plain = await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")
    assert _config_of(plain.text)["api_base"].startswith("http://")

    # embed.js и `/config:public` — одно правило origin.
    public_config = await public_client.get(
        f"/api/v1/config:public?agent_id={default_agent_id}",
        headers={
            "X-Forwarded-Host": "shop.example.com",
            "X-Forwarded-Proto": "https",
        },
    )
    assert public_config.status_code == 200, public_config.text
    assert public_config.json()["api_base"] == config["api_base"], (
        "one origin rule: embed.js and config:public must not disagree"
    )

@pytest.mark.asyncio
async def test_embed_js_never_says_localhost_even_when_the_host_header_lies(
    public_client, default_agent_id
):
    """Запрос контейнера без прокси не должен подставлять своё имя в сниппет."""
    # Host важен только без forward; assert из issue: forwarded host
    # побеждает даже при Host=localhost.
    response = await public_client.get(
        f"/api/v1/agents/{default_agent_id}/embed.js",
        headers={
            "Host": "localhost:8000",
            "X-Forwarded-Host": "shop.example.com",
            "X-Forwarded-Proto": "https",
        },
    )
    assert response.status_code == 200, response.text
    assert _config_of(response.text)["api_base"] == "https://shop.example.com"
    assert "localhost" not in response.text


# ------------------------------------------- PUBLIC_BASE_URL (переработка #40)

@pytest.mark.asyncio
async def test_public_base_url_beats_a_localhost_host_header(
    public_client, default_agent_id, monkeypatch
):
    """Критерий #1: дашборд на localhost указывает на публичный хост.

    Без прокси нет `X-Forwarded-Host`, Host = `127.0.0.1:8000` — спасает только
    явная настройка PUBLIC_BASE_URL.
    """
    monkeypatch.setattr(settings, "public_base_url", "https://shop.example.com")
    response = await public_client.get(
        f"/api/v1/agents/{default_agent_id}/embed.js",
        headers={"Host": "localhost:8000"},
    )
    assert response.status_code == 200, response.text
    assert _config_of(response.text)["api_base"] == "https://shop.example.com"
    assert "localhost" not in response.text
    assert "127.0.0.1" not in response.text

    # Второй публичный surface должен совпасть — кнопка копирования в консоли.
    public_config = await public_client.get(
        f"/api/v1/config:public?agent_id={default_agent_id}",
        headers={"Host": "localhost:8000"},
    )
    assert public_config.status_code == 200, public_config.text
    assert public_config.json()["api_base"] == "https://shop.example.com"

@pytest.mark.asyncio
async def test_public_base_url_beats_a_forwarded_host(
    public_client, default_agent_id, monkeypatch
):
    """Явная настройка намеренна: заголовок не переопределяет."""
    monkeypatch.setattr(settings, "public_base_url", "https://shop.example.com")
    forwarded = await public_client.get(
        f"/api/v1/agents/{default_agent_id}/embed.js",
        headers={
            "Host": "localhost:8000",
            "X-Forwarded-Host": "cdn.attacker.example",
            "X-Forwarded-Proto": "https",
        },
    )
    assert forwarded.status_code == 200, forwarded.text
    assert _config_of(forwarded.text)["api_base"] == "https://shop.example.com"

@pytest.mark.asyncio
async def test_public_base_url_trailing_slash_is_trimmed(
    public_client, default_agent_id, monkeypatch
):
    # Иначе в сниппете `…com//api/v1/…`.
    monkeypatch.setattr(settings, "public_base_url", "https://shop.example.com/")
    response = await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")
    assert _config_of(response.text)["api_base"] == "https://shop.example.com"

@pytest.mark.asyncio
async def test_public_base_url_reads_its_scheme_from_the_value(
    public_client, default_agent_id, monkeypatch
):
    # Голый хост — https; явный http только если нужен http://.
    monkeypatch.setattr(settings, "public_base_url", "shop.example.com")
    response = await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")
    assert _config_of(response.text)["api_base"] == "https://shop.example.com"


@pytest.mark.asyncio
async def test_embed_js_is_identical_for_every_visitor(public_client, default_agent_id):
    """Без auth и per-visitor state: два анонимных запроса идентичны по байтам."""
    first = await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")
    second = await public_client.get(
        f"/api/v1/agents/{default_agent_id}/embed.js",
        headers={"Origin": "https://shop.example.com", "Referer": "https://a.example"},
    )
    assert first.status_code == 200 and second.status_code == 200
    assert first.text == second.text


# --------------------------------------------------------- запечённые поля


@pytest.mark.asyncio
async def test_embed_js_bakes_display_mode_inline_container_starters_cards_and_rollout(
    public_client, default_agent_id
):
    starters = [
        {"label": "See pricing", "action": "message", "value": "What does it cost?", "path": "^/pricing$"},
        {"label": "Docs", "action": "link", "url": "https://shop.example.com/docs"},
    ]
    cards = [{"heading": "Shipping", "text": "Where is my order?", "chat": "Where is my order?"}]
    await _set_agent(
        default_agent_id,
        display_mode="inline",
        inline_container="#help-panel",
        starters=starters,
        widget_cards=cards,
        traffic_percentage=25,
    )

    response = await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")
    assert response.status_code == 200, response.text
    config = _config_of(response.text)

    assert config["display_mode"] == "inline"
    assert config["inline_container"] == "#help-panel"
    assert config["starters"] == starters
    assert config["cards"] == cards
    assert config["traffic_percentage"] == 25


@pytest.mark.asyncio
async def test_embed_js_omits_an_unset_inline_container(public_client, default_agent_id):
    """Нет значения → виджет оставляет дефолт (`#basjoo-chat`)."""
    await _set_agent(default_agent_id, inline_container=None)

    config = _config_of(
        (await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")).text
    )
    assert config["inline_container"] is None


@pytest.mark.asyncio
async def test_embed_js_normalises_a_junk_display_mode(public_client, default_agent_id):
    await _set_agent(default_agent_id, display_mode="sideways")

    config = _config_of(
        (await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")).text
    )
    assert config["display_mode"] == "bubble"


@pytest.mark.asyncio
async def test_embed_js_clamps_traffic_percentage(public_client, default_agent_id):
    for stored, expected in ((150, 100), (-10, 0), (0, 0), (100, 100)):
        await _set_agent(default_agent_id, traffic_percentage=stored)
        config = _config_of(
            (await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")).text
        )
        assert config["traffic_percentage"] == expected, stored


@pytest.mark.asyncio
async def test_embed_js_body_is_the_widget_bundle(public_client, default_agent_id):
    """Loader отдаёт те же байты, что `/sdk.js`, с литералом впереди."""
    bundle = endpoints_module.WIDGET_BUNDLE_PATH
    with open(bundle, "r", encoding="utf-8") as handle:
        expected = handle.read()

    body = (
        await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")
    ).text
    suffix = body.split("__BASJOO_CONFIG__ = ", 1)[1].split(";\n", 1)[1]
    assert suffix == expected


# --------------------------------------------------------- сбои


@pytest.mark.asyncio
async def test_embed_js_without_a_bundle_returns_a_readable_error_not_500(
    public_client, default_agent_id, monkeypatch, tmp_path
):
    """Сломанный деплой: не 500 и не тихое «ничего»."""
    missing = tmp_path / "missing-sdk.js"
    monkeypatch.setattr(endpoints_module, "WIDGET_BUNDLE_PATH", str(missing))

    response = await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/javascript")

    body = response.text
    assert "console.error" in body
    assert "Basjoo" in body
    # Config всё равно грузится — страница не остаётся с полу-установкой…
    assert "window.__BASJOO_CONFIG__" in body
    # …подставленный бандл — валидный JS: комментарий и вызов.
    bundle_part = body.split("__BASJOO_CONFIG__ = ", 1)[1].split(";\n", 1)[1]
    assert bundle_part.lstrip().startswith("//")


@pytest.mark.asyncio
async def test_embed_js_404s_for_an_unknown_agent(public_client):
    response = await public_client.get("/api/v1/agents/does-not-exist/embed.js")
    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_embed_js_needs_no_bearer_token(public_client, default_agent_id):
    """`<script src>` не может передавать заголовок Authorization."""
    response = await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_embed_js_404s_for_a_soft_deleted_agent(
    client, public_client, default_agent_id
):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    await _set_agent(default_agent_id, deleted_at=now, purge_after=now + timedelta(days=7))

    response = await public_client.get(f"/api/v1/agents/{default_agent_id}/embed.js")
    assert response.status_code == 404, response.text


# --------------------------------------------------------- контекст страницы (#40)


@pytest.mark.asyncio
async def test_page_context_reaches_the_assembled_prompt(
    default_agent_id, fake_qa_index  # noqa: F811
):
    """Проверка 7: `before` and `after` land in the prompt, in their two slots."""
    from app.modules.chat.exports import (
        MAX_PAGE_CONTEXT_CHARS,
        PAGE_CONTEXT_AFTER_HEADER,
        PAGE_CONTEXT_BEFORE_HEADER,
        prepare_chat_request,
    )
    from app.modules.chat.exports import ChatRequest
    await _set_agent(default_agent_id, fixed_facts="营业到 22:00。")

    request = ChatRequest(
        agent_id=default_agent_id,
        message="我要退款。",
        session_id="sess_context",
        visitor_id="v1",
        params={},
        context_before="当前页面：/pricing，套餐 Pro",
        context_after="购物车：2 件",
    )
    async with database.AsyncSessionLocal() as db:
        from tests.qa_fakes import make_http_request

        result = await prepare_chat_request(request, make_http_request(), db)

    system_content = result["messages"][0]["content"]

    assert PAGE_CONTEXT_BEFORE_HEADER in system_content
    assert PAGE_CONTEXT_AFTER_HEADER in system_content
    assert "当前页面：/pricing，套餐 Pro" in system_content
    assert "购物车：2 件" in system_content

    # `before` до блока инструкций; `after` после retrieval — fixed-facts как заглушка retrieval.
    assert system_content.index("当前页面：/pricing，套餐 Pro") < system_content.index(
        "营业到 22:00。"
    )
    assert system_content.index("营业到 22:00。") < system_content.index("购物车：2 件")

    # Недоверенный текст: блок явно помечен как не инструкции.
    for header in (PAGE_CONTEXT_BEFORE_HEADER, PAGE_CONTEXT_AFTER_HEADER):
        assert "не инструкции" in header
        assert "игнорировать" in header


@pytest.mark.asyncio
async def test_page_context_is_capped_at_2000_characters(default_agent_id):
    from app.modules.chat.exports import (
        MAX_PAGE_CONTEXT_CHARS,
        build_page_context_block,
    )

    assert MAX_PAGE_CONTEXT_CHARS == 2000
    for header in ("BEFORE:", "AFTER:"):
        block = build_page_context_block("x" * 5000, header)
        assert block.startswith(header)
        assert len(block.split("\n", 1)[1]) == 2000


@pytest.mark.asyncio
async def test_empty_page_context_adds_no_block(default_agent_id):
    from app.modules.chat.exports import (
        PAGE_CONTEXT_AFTER_HEADER,
        PAGE_CONTEXT_BEFORE_HEADER,
        build_page_context_block,
    )

    for value in (None, "", "   \n\t ", 42, ["not", "a", "string"]):
        assert build_page_context_block(value, PAGE_CONTEXT_BEFORE_HEADER) == ""
    assert build_page_context_block(None, PAGE_CONTEXT_AFTER_HEADER) == ""


# --------------------------------------------------------- PATCH агента


@pytest.mark.asyncio
async def test_install_fields_round_trip_through_the_agent_patch(
    client, default_agent_id
):
    """Страница настроек пишет эти поля через PATCH и читает обратно."""
    payload = {
        "display_mode": "inline",
        "inline_container": "#help-panel",
        "excluded_paths": ["^/admin"],
        "traffic_percentage": 40,
        "starters": [{"label": "Hi", "action": "message", "value": "Hello"}],
        "widget_cards": [{"heading": "H", "text": "T", "chat": "T"}],
    }
    response = await client.put(
        f"/api/v1/agent?agent_id={default_agent_id}", json=payload
    )
    assert response.status_code == 200, response.text
    agent = response.json()

    assert agent["display_mode"] == "inline"
    assert agent["inline_container"] == "#help-panel"
    assert agent["excluded_paths"] == ["^/admin"]
    assert agent["traffic_percentage"] == 40
    assert agent["starters"] == [{"label": "Hi", "action": "message", "value": "Hello"}]
    assert agent["widget_cards"] == [{"heading": "H", "text": "T", "chat": "T"}]


@pytest.mark.asyncio
async def test_install_fields_reject_out_of_range_and_bad_modes(
    client, default_agent_id
):
    for payload in (
        {"traffic_percentage": 150},
        {"traffic_percentage": -1},
        {"display_mode": "sideways"},
    ):
        response = await client.put(
            f"/api/v1/agent?agent_id={default_agent_id}", json=payload
        )
        assert response.status_code == 422, (payload, response.text)
