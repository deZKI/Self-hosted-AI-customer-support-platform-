"""#60 — matcher stdlib: normalize, match, order.
"""


import contextlib

import pytest
from sqlalchemy import event, text

import app.core.database as database
from app.modules.agents.models import Agent
from app.modules.knowledge.models import QaItem
from app.modules.agents.exports.services import keyword_mode_enabled
from app.modules.knowledge.services.keyword_match import (
    MIN_KEYWORD_LENGTH,
    match,
    normalize,
)
from app.modules.knowledge.exports.services import (
    KeywordHit,
    match_for_kb,
)

# --------------------------------------------------------------- нормализация

def test_normalize_folds_fullwidth_punctuation_and_letters():
    """IME даёт `，？！` и `Ａ`; обе стороны должны сойтись в середине."""
    assert normalize("Ａ，Ｂ？！") == "a b"
    assert normalize("　ｈｅｌｌｏ　") == "hello"

def test_normalize_lowercases():
    assert normalize("Return POLICY") == "return policy"

def test_normalize_turns_punctuation_into_a_separator():
    assert normalize("refund-window/30 days!") == "refund window 30 days"

def test_normalize_collapses_whitespace_and_strips():
    assert normalize("  a \t\n  b   c  ") == "a b c"

def test_normalize_empty_input():
    assert normalize("") == ""
    assert normalize("   ") == ""
    assert normalize("，？！") == ""

def test_normalize_keeps_underscore_and_digits():
    assert normalize("order_id 123") == "order_id 123"

# ------------------------------------------------------------ правило подстроки ≥2

def test_chinese_keyword_matches_as_substring():
    """Двухсимвольный CJK-keyword матчится внутри несегментированного предложения."""
    hit = match(
        [{"id": "q1", "question": "退款?", "answer": "30 天", "keywords": ["退款"],
          "hits": 0, "enabled": True}],
        "我要退款",
    )
    assert hit is not None
    assert hit.qa_id == "q1"
    assert hit.matched == ["退款"]

def test_single_char_keyword_never_matches():
    """Односимвольный keyword (напр. одна китайская иероглиф-буква или "a"): отвергается при записи и здесь тоже инертен.

    Строка, созданная до write-time валидации (или руками в БД), не должна
    превращать матчер в «совпадение с любой строкой, где есть эта буква».
    """
    hit = match(
        [{"id": "q1", "question": "退款?", "answer": "30 天", "keywords": ["款"],
          "hits": 0, "enabled": True}],
        "我要退款",
    )
    assert hit is None

def test_min_keyword_length_is_two():
    assert MIN_KEYWORD_LENGTH == 2

def test_token_boundary_is_documented_and_pinned():
    """Зафиксированное поведение: `ai` DOES match inside `said`.

    The rule allows a contiguous substring of ≥2 characters, so a two-letter
    keyword has no word-boundary protection. This is the interpretation the
    spec states; the test exists so a future change to it is a deliberate edit.
    """
    item = {"id": "q1", "question": "AI?", "answer": "yes", "keywords": ["ai"],
            "hits": 0, "enabled": True}
    hit = match([item], "he said nothing")
    assert hit is not None
    assert hit.matched == ["ai"]

def test_whole_token_match_also_works():
    item = {"id": "q1", "question": "AI?", "answer": "yes", "keywords": ["ai"],
            "hits": 0, "enabled": True}
    hit = match([item], "AI 客服在吗")
    assert hit is not None
    assert hit.matched == ["ai"]

def test_keyword_not_present_does_not_match():
    item = {"id": "q1", "question": "退款?", "answer": "30 天", "keywords": ["退款"],
            "hits": 0, "enabled": True}
    assert match([item], "你们几点营业") is None

def test_no_items_is_a_miss():
    assert match([], "退款") is None

def test_blank_message_is_a_miss():
    item = {"id": "q1", "question": "退款?", "answer": "30 天", "keywords": ["退款"],
            "hits": 0, "enabled": True}
    assert match([item], "   ，！ ") is None

# --------------------------------------------------------------- счёт и порядок

def test_score_is_one_point_per_matched_keyword():
    item = {"id": "q1", "question": "q", "answer": "a",
            "keywords": ["退款", "退货", "换货"], "hits": 0, "enabled": True}
    hit = match([item], "退款和退货怎么办")
    assert hit is not None
    assert hit.score == pytest.approx(2.0)
    assert hit.matched == ["退款", "退货"]

def test_score_is_a_float():
    item = {"id": "q1", "question": "q", "answer": "a", "keywords": ["退款"],
            "hits": 0, "enabled": True}
    hit = match([item], "退款")
    assert isinstance(hit.score, float)

def test_tie_break_prefers_higher_hits():
    """При равном счёте побеждает пара с большим числом ответов."""
    low = {"id": "qa_low", "question": "low", "answer": "L",
           "keywords": ["退款"], "hits": 1, "enabled": True}
    high = {"id": "qa_high", "question": "high", "answer": "H",
            "keywords": ["退款"], "hits": 9, "enabled": True}
    # Сначала заведомо проигрывающая строка: порядок обхода не решает.
    hit = match([low, high], "退款")
    assert hit is not None
    assert hit.qa_id == "qa_high", "higher `hits` must win an equal-score tie"

def test_tie_break_prefers_lower_id_when_hits_tie():
    """Равный score и hits: побеждает меньший `id`, ответ стабилен."""
    first = {"id": "qa_a", "question": "a", "answer": "A",
             "keywords": ["退款"], "hits": 2, "enabled": True}
    second = {"id": "qa_b", "question": "b", "answer": "B",
              "keywords": ["退款"], "hits": 2, "enabled": True}
    # Снова проигрывающая строка первой.
    hit = match([second, first], "退款")
    assert hit is not None
    assert hit.qa_id == "qa_a", "lower `id` must win a fully-tied match"

def test_higher_score_beats_higher_hits():
    """Счёт важнее: попадание с 2 ключами обгоняет 1 ключ с большим hits."""
    one = {"id": "qa_one", "question": "one", "answer": "1",
           "keywords": ["退款"], "hits": 50, "enabled": True}
    two = {"id": "qa_two", "question": "two", "answer": "2",
           "keywords": ["退款", "退货"], "hits": 0, "enabled": True}
    hit = match([one, two], "退款和退货")
    assert hit is not None
    assert hit.qa_id == "qa_two"

def test_order_is_deterministic_across_calls():
    items = [
        {"id": f"qa_{i:02d}", "question": "q", "answer": "a",
         "keywords": ["退款"], "hits": 3, "enabled": True}
        for i in range(20)
    ]
    ids = {match(items, "我想退款").qa_id for _ in range(10)}
    assert ids == {"qa_00"}

# ------------------------------------------------------------- правила исключения

def test_disabled_pair_is_never_matched():
    """`enabled=False` is invisible to the keyword path, even as the only row."""
    disabled = {"id": "qa_off", "question": "q", "answer": "a",
                "keywords": ["退款"], "hits": 99, "enabled": False}
    assert match([disabled], "我要退款") is None

def test_disabled_pair_does_not_shadow_an_enabled_one():
    disabled = {"id": "qa_aaa", "question": "off", "answer": "OFF",
                "keywords": ["退款", "退货"], "hits": 99, "enabled": False}
    enabled = {"id": "qa_zzz", "question": "on", "answer": "ON",
               "keywords": ["退款"], "hits": 0, "enabled": True}
    hit = match([disabled, enabled], "退款和退货")
    assert hit is not None
    assert hit.qa_id == "qa_zzz"

def test_pair_with_empty_keywords_is_never_matched():
    item = {"id": "qa_empty", "question": "q", "answer": "a",
            "keywords": [], "hits": 0, "enabled": True}
    assert match([item], "我要退款") is None

def test_pair_with_null_keywords_is_never_matched():
    item = {"id": "qa_none", "question": "q", "answer": "a",
            "keywords": None, "hits": 0, "enabled": True}
    assert match([item], "我要退款") is None

def test_keyword_is_normalised_on_the_pair_side_too():
    """Оператор может хранить full-width `Return` → `return`."""
    item = {"id": "qa_ret", "question": "q", "answer": "30 days",
            "keywords": ["Ｒｅｔｕｒｎ"], "hits": 0, "enabled": True}
    hit = match([item], "Return policy?")
    assert hit is not None
    assert hit.matched == ["return"]

# ---------------------------------------------------------- keyword_mode_enabled

@pytest.mark.parametrize("mode", ["keyword", "KEYWORD"])
def test_keyword_mode_enabled_for_keyword_modes(mode):
    assert keyword_mode_enabled({"fallback_mode": mode}) is True

@pytest.mark.parametrize("mode", ["off", "llm", "llm_then_keyword", "", "bogus", None])
def test_keyword_mode_disabled_for_other_modes(mode):
    """Устаревшие значения #44 читаются как `off` (#62 / D4)."""
    assert keyword_mode_enabled({"fallback_mode": mode}) is False

def test_keyword_mode_disabled_for_missing_column():
    """Объект агента до #60 без атрибута → `off`."""
    class LegacyAgent:
        pass

    assert keyword_mode_enabled(LegacyAgent()) is False

def test_keyword_mode_disabled_for_none_agent():
    assert keyword_mode_enabled(None) is False

# ------------------------------------------------------------------ KeywordHit

def test_keyword_hit_is_frozen():
    hit = KeywordHit(qa_id="q", question="q?", answer="a", score=1.0, matched=["k"])
    with pytest.raises(Exception):
        hit.qa_id = "other"  # type: ignore[misc]

# ------------------------------------------------------------- match_for_kb (БД)

async def _seed_pair(kb_id, question, answer, keywords, enabled=True, hits=0):
    async with database.AsyncSessionLocal() as session:
        item = QaItem(
            kb_id=kb_id,
            question=question,
            answer=answer,
            keywords=keywords,
            enabled=enabled,
            hits=hits,
        )
        session.add(item)
        await session.commit()
        return item.id

@contextlib.contextmanager
def _recording_selects(engine):
    """Yield the list of SELECTs issued while the block runs."""
    statements: list[str] = []

    def _before(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    target = engine.sync_engine
    event.listen(target, "before_cursor_execute", _before)
    try:
        yield statements
    finally:
        event.remove(target, "before_cursor_execute", _before)

async def test_match_for_kb_returns_the_pair_with_one_query(bound_kb_id):
    await _seed_pair(bound_kb_id, "退款怎么处理？", "收货后 30 天内可退。", ["退款", "退货"])
    await _seed_pair(bound_kb_id, "几点营业？", "10:00-22:00。", ["营业"])

    with _recording_selects(database.engine) as selects:
        async with database.AsyncSessionLocal() as session:
            hit = await match_for_kb(session, bound_kb_id, "我要退款")

    assert hit is not None
    assert hit.answer == "收货后 30 天内可退。"
    assert hit.matched == ["退款"]
    assert len(selects) == 1, f"match_for_kb must issue one SELECT, got {len(selects)}"
    assert "qa_items" in selects[0]

async def test_match_for_kb_ignores_disabled_rows(bound_kb_id):
    await _seed_pair(
        bound_kb_id, "退款怎么处理？", "不该出现", ["退款"], enabled=False
    )
    async with database.AsyncSessionLocal() as session:
        hit = await match_for_kb(session, bound_kb_id, "我要退款")
    assert hit is None

async def test_match_for_kb_ignores_rows_without_keywords(bound_kb_id):
    await _seed_pair(bound_kb_id, "退款怎么处理？", "不该出现", [])
    async with database.AsyncSessionLocal() as session:
        hit = await match_for_kb(session, bound_kb_id, "我要退款")
    assert hit is None

async def test_match_for_kb_unknown_kb_is_a_miss(unbound_kb_id):
    async with database.AsyncSessionLocal() as session:
        hit = await match_for_kb(session, "kb_does_not_exist_at_all", "我要退款")
    assert hit is None

async def test_match_for_kb_empty_kb_is_a_miss(unbound_kb_id):
    """Реальная KB без пар не должна падать."""
    async with database.AsyncSessionLocal() as session:
        hit = await match_for_kb(session, unbound_kb_id, "我要退款")
    assert hit is None

async def test_match_for_kb_scopes_to_the_kb(bound_kb_id, unbound_kb_id):
    """Пара в другой KB невидима."""
    await _seed_pair(unbound_kb_id, "退款怎么处理？", "别的 KB", ["退款"])
    async with database.AsyncSessionLocal() as session:
        hit = await match_for_kb(session, bound_kb_id, "我要退款")
    assert hit is None

async def test_match_for_kb_empty_kb_id_is_a_miss(setup_test_db):
    async with database.AsyncSessionLocal() as session:
        assert await match_for_kb(session, "", "我要退款") is None

# ------------------------------------------------------- контракт колонки модели

def test_agent_fallback_mode_column_shape():
    column = Agent.__table__.columns["fallback_mode"]
    assert column.nullable is False
    assert column.type.length == 20
    assert column.default is not None
    assert column.default.arg == "off"

def test_qa_item_keywords_column_shape():
    column = QaItem.__table__.columns["keywords"]
    assert column.nullable is True
    assert column.default is None
    # JSON, не Text: ORM round-trip списка без json.loads здесь.
    assert type(column.type).__name__ == "JSON"

async def test_agent_default_is_off_without_an_explicit_value(setup_test_db):
    """An upgrade that sets nothing gets `off` — the byte-for-byte default.

    Asserted against the row, not the Python instance: `Column(default=...)` is
    an INSERT-time default, so a freshly constructed object still reads None
    until it is flushed. What matters is what the database ends up holding.
    """
    async with database.AsyncSessionLocal() as session:
        agent = Agent(
            id="agent_default_mode",
            workspace_id=1,
            name="Default mode",
            system_prompt="x",
            model="gpt-4o-mini",
            is_active=True,
        )
        session.add(agent)
        await session.commit()

        row = await session.scalar(
            text("SELECT fallback_mode FROM agents WHERE id = 'agent_default_mode'")
        )
    assert row == "off"


def test_keywords_defaults_to_none():
    """Нет keywords — keyword-путь не обслуживает, не сюрприз `[]`."""
    item = QaItem(kb_id="kb", question="q", answer="a")
    assert item.keywords is None
