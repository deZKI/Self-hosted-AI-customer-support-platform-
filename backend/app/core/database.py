import logging
import os

from sqlalchemy.ext.asyncio import (
    create_async_engine,
    AsyncSession,
    async_sessionmaker,
)
from sqlalchemy.orm import declarative_base
from sqlalchemy.pool import NullPool

from app.core.config import (
    settings,
    DEFAULT_AGENT_MAX_TOKENS,
    DEFAULT_AGENT_SIMILARITY_THRESHOLD,
)
from app.core.encryption import encrypt_api_key

logger = logging.getLogger(__name__)


def _require_async_postgres_url(database_url: str) -> str:
    if database_url.startswith("postgresql+asyncpg://"):
        return database_url
    raise RuntimeError(
        "PostgreSQL is required. Set DATABASE_URL=postgresql+asyncpg://user:password@host:5432/database "
        "or POSTGRES_USER, POSTGRES_PASSWORD and POSTGRES_DB."
    )


def _create_engine(database_url: str):
    url = _require_async_postgres_url(database_url)
    # Tests open many short sessions, including a 100-way concurrent chat.
    # A small queue would reject the overflow. The application keeps a real pool.
    if os.getenv("BASJOO_TEST_MODE") == "1":
        return create_async_engine(
            url,
            echo=False,
            pool_pre_ping=True,
            poolclass=NullPool,
        )
    return create_async_engine(
        url,
        echo=False,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
    )


def _create_sessionmaker(engine):
    return async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )


database_url = _require_async_postgres_url(settings.database_url)
engine = _create_engine(database_url)
AsyncSessionLocal = _create_sessionmaker(engine)


def _build_default_agent(workspace_id: int):
    from app.modules.agents.models import Agent
    from app.modules.agents.prompt_templates import load_default_system_prompt

    raw_api_key = settings.deepseek_api_key

    return Agent(
        id=settings.default_agent_id,
        workspace_id=workspace_id,
        name="AI Agent",
        description="Default AI Customer Service Agent",
        system_prompt=load_default_system_prompt(),
        model="deepseek-v4-flash",
        temperature=0.7,
        max_tokens=DEFAULT_AGENT_MAX_TOKENS,
        api_key=encrypt_api_key(raw_api_key) if raw_api_key else "",
        api_base="https://api.deepseek.com/v1",
        provider_type="deepseek",
        top_k=5,
        similarity_threshold=DEFAULT_AGENT_SIMILARITY_THRESHOLD,
        enable_context=False,
    )


async def configure_database(new_database_url: str):
    global database_url, engine, AsyncSessionLocal
    await engine.dispose()
    database_url = _require_async_postgres_url(new_database_url)
    engine = _create_engine(database_url)
    AsyncSessionLocal = _create_sessionmaker(engine)


Base = declarative_base()


async def get_db():
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def init_db():
    """Insert the default workspace when it is missing.

    Schema changes belong to Alembic and run before the process starts.
    This function does not create or alter tables.
    """
    async with AsyncSessionLocal() as session:
        from sqlalchemy import select
        from app.modules.workspaces.models import Workspace, WorkspaceQuota
        from app.modules.agents.models import Agent

        result = await session.execute(
            select(Workspace).where(Workspace.owner_email == "admin@basjoo.com")
        )
        existing_workspace = result.scalar_one_or_none()

        if not existing_workspace:
            default_workspace = Workspace(
                name="Default Workspace", owner_email="admin@basjoo.com"
            )
            session.add(default_workspace)
            await session.flush()

            default_quota = WorkspaceQuota(workspace_id=default_workspace.id)
            session.add(default_quota)

            default_agent = None
            if settings.create_default_agent_on_bootstrap:
                default_agent = _build_default_agent(default_workspace.id)
                session.add(default_agent)
            await session.commit()

            logger.info(
                "Создано рабочее пространство по умолчанию: workspace_id=%s",
                default_workspace.id,
                extra={"event": "bootstrap.workspace.created", "workspace_id": default_workspace.id},
            )
            if default_agent:
                logger.info(
                    "Создан AI-ассистент по умолчанию: agent_id=%s",
                    default_agent.id,
                    extra={
                        "event": "bootstrap.agent.created",
                        "agent_id": default_agent.id,
                        "workspace_id": default_workspace.id,
                    },
                )
        else:
            agent_result = await session.execute(
                select(Agent.id)
                .where(Agent.workspace_id == existing_workspace.id)
                .limit(1)
            )
            existing_agent_id = agent_result.scalar_one_or_none()

            if existing_agent_id:
                logger.info(
                    "Рабочее пространство и AI-ассистент по умолчанию уже существуют: workspace_id=%s, agent_id=%s",
                    existing_workspace.id,
                    existing_agent_id,
                    extra={
                        "event": "bootstrap.already_present",
                        "workspace_id": existing_workspace.id,
                        "agent_id": existing_agent_id,
                    },
                )
            elif settings.create_default_agent_on_bootstrap:
                default_agent = _build_default_agent(existing_workspace.id)
                session.add(default_agent)
                await session.commit()

                logger.info(
                    "Для существующего рабочего пространства создан AI-ассистент: workspace_id=%s, agent_id=%s",
                    existing_workspace.id,
                    default_agent.id,
                    extra={
                        "event": "bootstrap.agent.created",
                        "workspace_id": existing_workspace.id,
                        "agent_id": default_agent.id,
                    },
                )
            else:
                logger.info(
                    "Рабочее пространство по умолчанию уже есть (workspace_id=%s); AI-ассистент не создан автоматически",
                    existing_workspace.id,
                    extra={
                        "event": "bootstrap.agent.skipped",
                        "workspace_id": existing_workspace.id,
                    },
                )
                # Startup does not create a demo agent or knowledge base. An operator
                # creates both from the console. CREATE_DEFAULT_AGENT_ON_BOOTSTRAP
                # remains the only opt-in that inserts an agent during init.
