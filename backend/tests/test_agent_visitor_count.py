"""`visitor_count` в payload агента — уникальные посетители, не сессии.

Один агент, пять сессий: три с одним visitor_id, одна со вторым, одна анонимная
(`visitor_id=None`). Счётчик должен быть 2 — подсчёт строк дал бы 5, голый
distinct без фильтра — 3.
"""

import app.core.database as database
from sqlalchemy import select
from app.modules.agents.exports.services import build_agent_config_with_stats
from app.modules.agents.models import Agent
from app.modules.chat.models import ChatSession


async def test_visitor_count_counts_distinct_non_empty_visitors(setup_test_db):
    async with database.AsyncSessionLocal() as session:
        agent = (
            await session.execute(
                select(Agent).where(Agent.is_active).order_by(Agent.created_at)
            )
        ).scalars().first()
        assert agent is not None

        session.add_all(
            [
                ChatSession(
                    agent_id=agent.id,
                    session_id="sess_a1",
                    visitor_id="visitor_A",
                ),
                ChatSession(
                    agent_id=agent.id,
                    session_id="sess_a2",
                    visitor_id="visitor_A",
                ),
                ChatSession(
                    agent_id=agent.id,
                    session_id="sess_a3",
                    visitor_id="visitor_A",
                ),
                ChatSession(
                    agent_id=agent.id,
                    session_id="sess_b1",
                    visitor_id="visitor_B",
                ),
                ChatSession(
                    agent_id=agent.id,
                    session_id="sess_anon",
                    visitor_id=None,
                ),
            ]
        )
        await session.commit()

        config = await build_agent_config_with_stats(agent, session)

    assert config["visitor_count"] == 2
    # Два других счётчика сохраняют свой смысл в том же payload.
    assert config["active_session_count"] == 5
