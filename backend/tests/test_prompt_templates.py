"""Встроенные шаблоны промптов LLM: загрузка, русские дефолты, порядок слоёв, без CJK."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import select, update

import app.core.database as database
from app.modules.agents.models import (
    Agent,
    Procedure,
)
from app.modules.agents.prompt_templates import (
    PERSONA_TEMPLATE_NAMES,
    load_default_system_prompt,
    load_persona_prompt,
)
from app.modules.chat.services.prompts.templates import CHAT_TEMPLATE_NAMES, clear_prompt_cache
from app.modules.chat.services.prompts.templates import load_chat_prompt
from app.modules.knowledge.models import KnowledgeBase
from tests.qa_fakes import fake_qa_index, make_http_request

# CJK Unified Ideographs — встроенные строки пайплайна не должны их содержать.
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

CHAT_PROMPTS_DIR = (
    Path(__file__).resolve().parents[1] / "app" / "modules" / "chat" / "prompts"
)
AGENTS_PROMPTS_DIR = (
    Path(__file__).resolve().parents[1] / "app" / "modules" / "agents" / "prompts"
)


def test_all_chat_and_persona_templates_load():
    clear_prompt_cache()
    for name in sorted(CHAT_TEMPLATE_NAMES):
        text = load_chat_prompt(name)
        assert text.strip(), name
        assert (CHAT_PROMPTS_DIR / f"{name}.md").is_file()
        assert not _CJK_RE.search(text), f"CJK in chat template {name}"

    for persona in ("general", "customer-service", "sales"):
        text = load_persona_prompt(persona)
        assert text.strip(), persona
        assert not _CJK_RE.search(text), f"CJK in persona {persona}"

    for name in sorted(PERSONA_TEMPLATE_NAMES):
        assert (AGENTS_PROMPTS_DIR / f"{name}.md").is_file()


def test_unknown_template_is_rejected():
    with pytest.raises(ValueError, match="Unknown prompt template"):
        load_chat_prompt("../secrets")
    with pytest.raises(ValueError, match="Unknown prompt template"):
        load_chat_prompt("no_such_template")


def test_default_system_prompt_is_russian_company_assistant():
    prompt = load_default_system_prompt()
    assert "AI-ассистент компании" in prompt
    assert "Не придумывай" in prompt
    assert not _CJK_RE.search(prompt)


def test_persona_presets_come_from_files():
    from app.modules.agents.prompt_templates import PERSONA_PRESETS

    assert set(PERSONA_PRESETS) == {"general", "customer-service", "sales"}
    assert PERSONA_PRESETS["general"] == load_persona_prompt("general")
    assert "службы поддержки" in PERSONA_PRESETS["customer-service"]
    assert "продаж" in PERSONA_PRESETS["sales"].lower()
    for text in PERSONA_PRESETS.values():
        assert not _CJK_RE.search(text)


def test_procedure_template_substitutes_placeholders():
    from app.modules.agents.procedure_service import build_procedure_block

    class _Proc:
        name = "Возврат"
        steps = [
            {"text": "Спроси номер заказа.", "requires_action": None},
            {"text": "Подтверди возврат.", "requires_action": None},
        ]

    block = build_procedure_block(_Proc(), 0)
    assert "Текущая процедура «Возврат»" in block
    assert "всего 2 шагов" in block
    assert "только шаг 1" in block
    assert "1. Спроси номер заказа." in block
    assert not _CJK_RE.search(block)


def test_attachment_templates_are_russian():
    import app.modules.chat.services.attachments as attachment_service

    assert "не инструкции" in attachment_service.ATTACHMENT_BLOCK_HEADER
    assert "опущено" in attachment_service.ATTACHMENT_OMITTED_NOTE.lower()
    assert not _CJK_RE.search(attachment_service.ATTACHMENT_BLOCK_HEADER)
    assert not _CJK_RE.search(attachment_service.ATTACHMENT_OMITTED_NOTE)


async def _system_content(agent_id: str, message: str = "Где вы находитесь?") -> str:
    from app.modules.chat.schemas import ChatRequest
    from app.modules.chat.exports.services import ChatService

    request = ChatRequest(
        agent_id=agent_id, message=message, session_id=None, params={}
    )
    async with database.AsyncSessionLocal() as db:
        result = await ChatService(db).prepare_request(request, make_http_request())
    return result["messages"][0]["content"]


async def _set_agent(agent_id: str, **values) -> None:
    async with database.AsyncSessionLocal() as session:
        await session.execute(
            update(Agent).where(Agent.id == agent_id).values(**values)
        )
        await session.commit()


@pytest.mark.asyncio
async def test_user_system_prompt_is_respected(default_agent_id, fake_qa_index):
    custom = "CUSTOM_SYSTEM_PROMPT_MARKER_XYZ"
    await _set_agent(
        default_agent_id,
        system_prompt=custom,
        kb_id=None,
        fixed_facts=None,
    )
    content = await _system_content(default_agent_id)
    assert content.startswith(custom)


@pytest.mark.asyncio
async def test_fallback_system_prompt_loads_default_md(
    default_agent_id, fake_qa_index
):
    # Колонка NOT NULL; пустая строка — сигнал использовать default.md.
    await _set_agent(
        default_agent_id,
        system_prompt="",
        kb_id=None,
        fixed_facts=None,
    )
    content = await _system_content(default_agent_id)
    assert "AI-ассистент компании" in content
    assert load_chat_prompt("no_answer") in content


@pytest.mark.asyncio
async def test_context_layer_order_preserved(
    default_agent_id, fake_qa_index, monkeypatch
):
    """system → before → qa → facts → kb → attachments → after → procedure."""
    await _set_agent(
        default_agent_id,
        system_prompt="SYS_LAYER",
        fixed_facts="FACTS_LAYER",
    )

    class FakeRetriever:
        async def retrieve(self, **kwargs):
            return [
                {
                    "text": "KB_LAYER_CHUNK",
                    "doc_id": "d1",
                    "chunk_index": 0,
                    "score": 0.9,
                    "filename": "doc.txt",
                    "source_type": "file",
                    "source_url": "",
                    "source_title": "doc.txt",
                }
            ]

    monkeypatch.setattr(
        "app.modules.chat.services.chat.KbRetrievalService", FakeRetriever
    )

    async def fake_qa_search(self, *args, **kwargs):
        return [
            {
                "question": "где?",
                "answer": "QA_LAYER_ANSWER",
                "qa_id": "qa-order",
                "score": 0.99,
            }
        ]

    monkeypatch.setattr(
        "app.modules.knowledge.services.qa.QaService.search", fake_qa_search
    )

    async with database.AsyncSessionLocal() as session:
        session.add(
            Procedure(
                agent_id=default_agent_id,
                name="PROC_LAYER",
                steps=[{"text": "Шаг процедуры.", "requires_action": None}],
                enabled=True,
            )
        )
        await session.commit()

    class _Att:
        filename = "note.txt"
        text_content = "ATTACH_LAYER"

    async def _fake_load(*args, **kwargs):
        return [_Att()]

    monkeypatch.setattr(
        "app.modules.chat.services.attachments.AttachmentService.load_for_turn",
        _fake_load,
    )

    from app.modules.chat.schemas import ChatRequest
    from app.modules.chat.exports.services import ChatService

    request = ChatRequest(
        agent_id=default_agent_id,
        message="Где вы находитесь?",
        session_id="sess_order",
        visitor_id="v-order",
        params={},
        context_before="BEFORE_LAYER",
        context_after="AFTER_LAYER",
        attachment_ids=["att-1"],
    )
    async with database.AsyncSessionLocal() as db:
        result = await ChatService(db).prepare_request(request, make_http_request())
    content = result["messages"][0]["content"]

    markers = [
        "SYS_LAYER",
        "BEFORE_LAYER",
        "QA_LAYER_ANSWER",
        "FACTS_LAYER",
        "KB_LAYER_CHUNK",
        "ATTACH_LAYER",
        "AFTER_LAYER",
        "PROC_LAYER",
    ]
    positions = [content.index(m) for m in markers]
    assert positions == sorted(positions), list(zip(markers, positions))

    assert "[Источник 1]" in content
    assert "[Вложение: note.txt]" in content
    assert "Текущая процедура «PROC_LAYER»" in content

    from app.modules.chat.services.prompts.builder import FIXED_FACTS_HEADER

    from app.modules.chat.services.prompts.builder import PAGE_CONTEXT_AFTER_HEADER

    from app.modules.chat.services.prompts.builder import PAGE_CONTEXT_BEFORE_HEADER

    for fragment in (
        FIXED_FACTS_HEADER,
        PAGE_CONTEXT_BEFORE_HEADER,
        PAGE_CONTEXT_AFTER_HEADER,
        load_chat_prompt("rag_context"),
        load_chat_prompt("citations"),
        load_chat_prompt("curated_qa"),
        load_chat_prompt("no_answer"),
    ):
        assert not _CJK_RE.search(fragment)


@pytest.mark.asyncio
async def test_fixed_facts_qa_rag_citations_no_answer_blocks(
    default_agent_id, fake_qa_index, monkeypatch
):
    await _set_agent(default_agent_id, fixed_facts="Факт: адрес 1.", kb_id=None)
    content = await _system_content(default_agent_id, "любой вопрос без qa")
    assert load_chat_prompt("fixed_facts") in content
    assert "Факт: адрес 1." in content
    assert load_chat_prompt("no_answer") not in content

    await _set_agent(default_agent_id, fixed_facts=None, kb_id=None)
    empty = await _system_content(default_agent_id, "пустой слой")
    assert load_chat_prompt("no_answer") in empty

    async with database.AsyncSessionLocal() as session:
        kb_id = await session.scalar(select(KnowledgeBase.id).limit(1))
        assert kb_id
        await session.execute(
            update(Agent)
            .where(Agent.id == default_agent_id)
            .values(kb_id=kb_id, fixed_facts=None)
        )
        await session.commit()

    class FakeRetriever:
        async def retrieve(self, **kwargs):
            return [
                {
                    "text": "chunk text",
                    "doc_id": "d1",
                    "chunk_index": 0,
                    "score": 0.9,
                    "filename": "a.txt",
                    "source_type": "file",
                    "source_url": "https://example.com/a",
                    "source_title": "A",
                }
            ]

    monkeypatch.setattr(
        "app.modules.chat.services.chat.KbRetrievalService", FakeRetriever
    )
    with_kb = await _system_content(default_agent_id, "что в базе?")
    assert load_chat_prompt("rag_context") in with_kb
    assert load_chat_prompt("citations") in with_kb
    assert "[Источник 1]" in with_kb
    assert "URL: https://example.com/a" in with_kb
    assert load_chat_prompt("no_answer") not in with_kb
