"""PostgreSQL schema contracts previously covered by SQLite startup migrations.

Those scripts upgraded old SQLite files in place. The application no longer
ships that path: Alembic's initial revision is the schema. These tests check
the invariants that still matter on an empty PostgreSQL database.
"""

import asyncio

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

import app.core.database as database
from app.modules.agents.models import Agent
from app.modules.chat.models import ChatSession


@pytest.mark.database
def test_alembic_round_trip_and_model_match(postgres_schema):
    import os
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    url = postgres_schema
    backend_dir = Path(__file__).resolve().parents[1]
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = url
    try:
        config = Config(str(backend_dir / "alembic.ini"))
        config.set_main_option("script_location", str(backend_dir / "alembic"))
        command.downgrade(config, "base")
        command.upgrade(config, "head")
        command.check(config)
    finally:
        if previous is not None:
            os.environ["DATABASE_URL"] = previous


@pytest.mark.asyncio
async def test_initial_revision_creates_tables_added_after_the_first_sqlite_file(setup_test_db):
    async with database.AsyncSessionLocal() as session:
        tables = set(
            (
                await session.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public'"
                    )
                )
            ).scalars()
        )
        session_columns = set(
            (
                await session.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'chat_sessions'"
                    )
                )
            ).scalars()
        )
        agent_columns = set(
            (
                await session.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'agents'"
                    )
                )
            ).scalars()
        )
        index_sql = (
            await session.execute(
                text(
                    "SELECT pg_get_indexdef(i.oid) "
                    "FROM pg_class i "
                    "WHERE i.relname = 'uq_chat_sessions_active_session'"
                )
            )
        ).scalar_one()

    assert {"chat_attachments", "reply_macros", "leads", "webhook_deliveries"} <= tables
    assert "closed_by" in session_columns
    assert "fallback_mode" in agent_columns
    assert "WHERE" in index_sql
    assert "closed" in index_sql


@pytest.mark.asyncio
async def test_closed_sessions_do_not_occupy_the_active_slot(setup_test_db):
    async with database.AsyncSessionLocal() as session:
        agent_id = (await session.execute(select(Agent.id).limit(1))).scalar_one()
        session.add(ChatSession(agent_id=agent_id, session_id="same", status="closed"))
        session.add(ChatSession(agent_id=agent_id, session_id="same", status="closed"))
        await session.commit()

    async with database.AsyncSessionLocal() as session:
        opened = ChatSession(agent_id=agent_id, session_id="same", status="active")
        session.add(opened)
        await session.commit()
        stored = await session.get(ChatSession, opened.id)
        assert stored.created_at.tzinfo is not None
        session.add(ChatSession(agent_id=agent_id, session_id="same", status="active"))
        with pytest.raises(IntegrityError):
            await session.commit()


@pytest.mark.asyncio
async def test_concurrent_active_sessions_keep_one_row(setup_test_db):
    async with database.AsyncSessionLocal() as session:
        agent_id = (await session.execute(select(Agent.id).limit(1))).scalar_one()

    async def open_session():
        async with database.AsyncSessionLocal() as session:
            session.add(
                ChatSession(agent_id=agent_id, session_id="race", status="active")
            )
            await session.commit()

    results = await asyncio.gather(open_session(), open_session(), return_exceptions=True)
    successes = [item for item in results if item is None]
    failures = [item for item in results if isinstance(item, IntegrityError)]
    assert len(successes) == 1
    assert len(failures) == 1
