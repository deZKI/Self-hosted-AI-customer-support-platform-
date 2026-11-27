import asyncio
import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.database import Base  # noqa: E402
import app.models_registry  # noqa: E402,F401

config = context.config
if config.config_file_name is not None:
    # The default fileConfig disables every logger that already exists. Tests
    # and the app import those loggers before the first migration, so an
    # in-process `alembic upgrade` would swallow later INFO lines.
    fileConfig(config.config_file_name, disable_existing_loggers=False)
    # Restore the application logging format/handlers after Alembic's fileConfig.
    try:
        from app.core.logging import ensure_logging_after_alembic

        ensure_logging_after_alembic()
    except Exception:
        pass

target_metadata = Base.metadata


def get_url() -> str:
    # Read the environment at call time so tests can point Alembic at a
    # throwaway database without reconstructing Settings.
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        from app.core.config import settings

        url = settings.database_url

    if not url.startswith("postgresql+asyncpg://"):
        raise RuntimeError(
            "Alembic requires DATABASE_URL=postgresql+asyncpg://user:password@host:5432/database"
        )
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = create_async_engine(get_url(), poolclass=pool.NullPool)
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
