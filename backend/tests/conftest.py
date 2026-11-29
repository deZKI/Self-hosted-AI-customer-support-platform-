import asyncio
import os
import socket
from pathlib import Path
from urllib.parse import quote_plus
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.engine.url import make_url

BACKEND_DIR = Path(__file__).resolve().parents[1]
TEST_DB_DIR = BACKEND_DIR / ".pytest_dbs"
TEST_UPLOAD_DIR = BACKEND_DIR / ".pytest_uploads"

os.environ["BASJOO_TEST_MODE"] = "1"
os.environ["KB_UPLOAD_ROOT"] = str(TEST_UPLOAD_DIR)


def _assert_test_database(url: str) -> str:
    name = make_url(url).database or ""
    if not name.endswith("_test"):
        raise RuntimeError(
            f"Refusing to run tests against database {name!r}. "
            "The database name must end with _test."
        )
    return url


def _test_database_url() -> str:
    explicit = os.environ.get("TEST_DATABASE_URL", "").strip()
    if explicit:
        return _assert_test_database(explicit)
    user = os.environ.get("POSTGRES_USER", "basjoo")
    password = os.environ.get("POSTGRES_PASSWORD", "") or "missing-test-password"
    host = os.environ.get("POSTGRES_HOST", "127.0.0.1")
    port = os.environ.get("POSTGRES_PORT", "5432")
    # POSTGRES_DB is the application database. Tests never use that name.
    url = (
        f"postgresql+asyncpg://{quote_plus(user)}:{quote_plus(password)}"
        f"@{host}:{port}/basjoo_test"
    )
    return _assert_test_database(url)


os.environ["DATABASE_URL"] = _test_database_url()


def _with_database(url: str, database: str) -> str:
    return _assert_test_database(
        make_url(url).set(database=database).render_as_string(hide_password=False)
    )


async def _ensure_database(url: str) -> None:
    import asyncpg

    parsed = make_url(url)
    name = parsed.database or ""
    _assert_test_database(url)
    connection = await asyncpg.connect(
        user=parsed.username,
        password=parsed.password,
        host=parsed.host,
        port=parsed.port or 5432,
        database="postgres",
    )
    try:
        exists = await connection.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1", name
        )
        if not exists:
            await connection.execute(f'CREATE DATABASE "{name}"')
    finally:
        await connection.close()


def _run_alembic(url: str, action: str, revision: str = "head") -> None:
    from alembic import command
    from alembic.config import Config

    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = url
    try:
        config = Config(str(BACKEND_DIR / "alembic.ini"))
        config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
        if action == "upgrade":
            command.upgrade(config, revision)
        elif action == "downgrade":
            command.downgrade(config, revision)
        elif action == "check":
            command.check(config)
        else:
            raise RuntimeError(f"Unknown alembic action {action}")
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous


@pytest.fixture(scope="session")
def postgres_schema():
    """Создать тестовые БД и один раз прогнать Alembic. Другие БД не затрагиваются."""
    test_url = os.environ["DATABASE_URL"]
    alembic_url = _with_database(test_url, "basjoo_alembic_test")
    asyncio.run(_ensure_database(test_url))
    asyncio.run(_ensure_database(alembic_url))
    _run_alembic(test_url, "upgrade", "head")
    return alembic_url


async def reset_test_tables() -> None:
    import app.models_registry  # noqa: F401

    names = [table.name for table in database.Base.metadata.sorted_tables]
    quoted = ", ".join(f'"{name}"' for name in names)
    async with database.engine.begin() as connection:
        await connection.execute(
            text(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE")
        )


def pytest_collection_modifyitems(config, items):
    database_fixtures = {
        "setup_test_db",
        "client",
        "public_client",
        "default_agent_id",
        "bound_kb_id",
        "unbound_kb_id",
        "support_client",
        "readonly_client",
        "clean_workspace",
        "postgres_schema",
    }
    for item in items:
        if "database" in item.keywords or database_fixtures.intersection(item.fixturenames):
            item.add_marker(pytest.mark.database)


def _host_resolves(host: str) -> bool:
    try:
        socket.gethostbyname(host)
        return True
    except OSError:
        return False


os.environ.setdefault(
    "REDIS_URL",
    "redis://redis:6379/0" if _host_resolves("redis") else "redis://localhost:6379/0",
)
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ["SECRET_KEY_FILE"] = "/tmp/basjoo_test_secret.key"
os.environ["ENCRYPTION_KEY_FILE"] = "/tmp/basjoo_test_encryption.key"
os.environ["CREATE_DEFAULT_AGENT_ON_BOOTSTRAP"] = "true"

import app.core.database as database
from app.core.database import configure_database, init_db


@pytest.fixture(autouse=True)
def mock_llm_service(monkeypatch, request):
    integration_fixtures = {"client", "public_client", "default_agent_id"}
    if not integration_fixtures.intersection(set(request.fixturenames)):
        return

    from app.integrations.llm import MockLLMService

    def _mock_get_llm_service(*args, **kwargs):
        model = kwargs.get("model") or "mock-model"
        return MockLLMService(model=model)

    monkeypatch.setattr(
        "app.integrations.llm.factory.get_llm_service", _mock_get_llm_service
    )
    monkeypatch.setattr(
        "app.integrations.llm.get_llm_service", _mock_get_llm_service
    )
    monkeypatch.setattr("app.modules.chat.services.chat.get_llm_service", _mock_get_llm_service)
    monkeypatch.setattr(
        "app.modules.agents.router.get_llm_service", _mock_get_llm_service
    )


async def reset_quota():
    async with database.AsyncSessionLocal() as session:
        from app.modules.workspaces.models import WorkspaceQuota

        result = await session.execute(select(WorkspaceQuota))
        quotas = result.scalars().all()
        for quota in quotas:
            quota.used_urls = 0
            quota.used_qa_items = 0
            quota.used_total_text_mb = 0.0
        await session.commit()


async def ensure_test_admin_token() -> str:
    from app.modules.users.models import AdminUser
    from app.modules.workspaces.models import (
        Workspace,
        WorkspaceQuota,
    )
    from app.modules.auth.exports.services import AuthService

    async with database.AsyncSessionLocal() as session:
        # Гарантируем наличие workspace
        workspace_result = await session.execute(
            select(Workspace).order_by(Workspace.id).limit(1)
        )
        workspace = workspace_result.scalar_one_or_none()
        if not workspace:
            workspace = Workspace(name="Test Workspace", owner_email="test@example.com")
            session.add(workspace)
            await session.flush()
            session.add(WorkspaceQuota(workspace_id=workspace.id))
            await session.commit()

        result = await session.execute(
            select(AdminUser).order_by(AdminUser.id).limit(1)
        )
        admin = result.scalar_one_or_none()
        auth_service = AuthService(session)

        if not admin:
            admin = await auth_service.create_admin(
                email="test@example.com",
                password="testpassword123",
                name="Test Admin",
                role="super_admin",
                workspace_id=workspace.id,
            )
        elif admin.workspace_id is None:
            admin.workspace_id = workspace.id
            await session.commit()

        return auth_service.create_access_token({"sub": str(admin.id)})


@pytest_asyncio.fixture(scope="session", loop_scope="session", autouse=True)
async def prepare_test_db_dir():
    TEST_DB_DIR.mkdir(exist_ok=True)
    yield


# Login attempts are rate-limited per client IP in a *shared* Redis, and every
# test client presents the same address, so the counter survives from one run
# (and one test) to the next. Without this, a suite run five logins deep starts
# returning 429 and `test_login` fails for a reason that has nothing to do with
# login. The limiter itself is covered by its own tests, which seed the key
# deliberately, so clearing before each test hides nothing.
@pytest.fixture(autouse=True)
def clear_login_rate_limit():
    """Сбросить sliding-window лимитера логина перед каждым тестом."""
    import redis as redis_lib

    url = os.environ.get("REDIS_URL", "")
    try:
        client = redis_lib.Redis.from_url(url, socket_connect_timeout=1)
        for prefix in ("login:ip:*", "login:acct:*"):
            for key in client.scan_iter(prefix):
                client.delete(key)
        client.close()
    except Exception:
        # No Redis in this environment: the in-memory fallback is already
        # per-process and cannot leak between runs.
        pass
    yield


TEST_KB_EMBEDDING_PROVIDER = "jina"
TEST_KB_EMBEDDING_MODEL = "jina-embeddings-v3"
TEST_KB_EMBEDDING_DIMENSION = 1024
TEST_KB_EMBEDDING_KEY = "test-kb-embedding-key"

def make_test_kb(
    workspace_id: int,
    name: str,
    *,
    status: str = "active",
    embedding_provider: str = TEST_KB_EMBEDDING_PROVIDER,
    embedding_model: str = TEST_KB_EMBEDDING_MODEL,
    embedding_dimension: int = TEST_KB_EMBEDDING_DIMENSION,
):
    """Несохранённая строка KnowledgeBase для фикстур.

    Вставка напрямую (без Qdrant), чтобы DB-фикстуры оставались герметичными;
    здесь под прицелом API-слой, а не vector store.
    """
    import uuid

    from app.core.encryption import encrypt_api_key
    from app.modules.knowledge.models import KnowledgeBase

    kb_id = str(uuid.uuid4())
    return KnowledgeBase(
        id=kb_id,
        workspace_id=workspace_id,
        name=name,
        embedding_provider=embedding_provider,
        embedding_model=embedding_model,
        embedding_base_url="https://api.jina.ai/v1",
        embedding_api_key=encrypt_api_key(TEST_KB_EMBEDDING_KEY),
        embedding_batch_size=4,
        embedding_dimension=embedding_dimension,
        qdrant_collection=f"kb_{kb_id.replace('-', '')[:12]}",
        chunk_size=512,
        chunk_overlap=64,
        status=status,
    )

@pytest_asyncio.fixture(loop_scope="function")
async def setup_test_db(prepare_test_db_dir, postgres_schema):
    await configure_database(os.environ["DATABASE_URL"])
    await reset_test_tables()
    await init_db()

    async with database.AsyncSessionLocal() as session:
        from app.core.encryption import encrypt_api_key
        from app.modules.agents.models import Agent
        from app.modules.knowledge.models import KnowledgeBase
        from app.modules.workspaces.models import (
            Workspace,
            WorkspaceQuota,
        )

        workspace_result = await session.execute(
            select(Workspace).order_by(Workspace.id).limit(1)
        )
        workspace = workspace_result.scalar_one_or_none()
        if not workspace:
            workspace = Workspace(
                name="Test Workspace", owner_email="test@example.com"
            )
            session.add(workspace)
            await session.flush()
            session.add(WorkspaceQuota(workspace_id=workspace.id))
            await session.flush()

        result = await session.execute(
            select(Agent).where(Agent.is_active).order_by(Agent.created_at)
        )
        agent = result.scalars().first()
        if not agent:
            agent = Agent(
                workspace_id=workspace.id,
                name="Test Agent",
                description="Default test agent",
                model="deepseek-v4-flash",
                api_base="https://api.deepseek.com/v1",
                provider_type="deepseek",
            )
            session.add(agent)
            await session.flush()

        # Задача #19: прод-чат отклоняет агента без ключа. Поведенческие тесты
        # мокают `get_llm_service` (см. `mock_llm_service` выше), поэтому
        # dummy-ключа в БД хватает пройти гейт без провайдера. Тесты на 400
        # создают своего keyless-агента.
        if not agent.api_key:
            agent.api_key = encrypt_api_key("test-llm-key")

        # У каждого тестового агента активная KB; embedding-конфиг на KB, ключ агенту не нужен.
        if not agent.kb_id:
            bound_kb = make_test_kb(workspace.id, "Bound Test KB")
            session.add(bound_kb)
            await session.flush()
            agent.kb_id = bound_kb.id

        unbound_exists = await session.scalar(
            select(KnowledgeBase.id).where(KnowledgeBase.name == "Unbound Test KB")
        )
        if not unbound_exists:
            session.add(make_test_kb(workspace.id, "Unbound Test KB"))

        await session.commit()

    await reset_quota()
    yield

@pytest_asyncio.fixture(loop_scope="function")
async def bound_kb_id(setup_test_db):
    """KB, привязанная к дефолтному тестовому агенту."""
    async with database.AsyncSessionLocal() as session:
        from app.modules.agents.models import Agent

        agent = (
            await session.execute(
                select(Agent).where(Agent.is_active).order_by(Agent.created_at)
            )
        ).scalars().first()
        assert agent is not None and agent.kb_id, "Default agent must have a KB bound"
        return agent.kb_id


@pytest_asyncio.fixture(loop_scope="function")
async def unbound_kb_id(setup_test_db):
    """Вторая активная KB, к которой не привязан ни один агент."""
    async with database.AsyncSessionLocal() as session:
        from app.modules.knowledge.models import KnowledgeBase

        kb_id = await session.scalar(
            select(KnowledgeBase.id).where(KnowledgeBase.name == "Unbound Test KB")
        )
        assert kb_id, "setup_test_db must seed the unbound KB"
        return kb_id

@pytest_asyncio.fixture(loop_scope="function")
async def default_agent_id(setup_test_db):
    async with database.AsyncSessionLocal() as session:
        from app.modules.agents.models import Agent

        result = await session.execute(
            select(Agent)
            .where(Agent.is_active == True)
            .order_by(Agent.created_at)
            .limit(1)
        )
        agent = result.scalar_one_or_none()
        assert agent is not None
        return agent.id


@pytest_asyncio.fixture(loop_scope="function")
async def public_client(setup_test_db):
    from app.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", timeout=30.0
    ) as ac:
        yield ac


async def _ensure_test_admin_with_role(
    role: str, workspace_id: int | None = None
) -> str:
    """Создать админа с заданной ролью и вернуть валидный JWT."""
    from app.modules.users.models import AdminUser
    from app.modules.workspaces.models import (
        Workspace,
        WorkspaceQuota,
    )
    from app.modules.auth.exports.services import AuthService

    async with database.AsyncSessionLocal() as session:
        # Гарантируем workspace, если id не передан
        if workspace_id is None:
            workspace_result = await session.execute(
                select(Workspace).order_by(Workspace.id).limit(1)
            )
            workspace = workspace_result.scalar_one_or_none()
            if not workspace:
                workspace = Workspace(
                    name="Test Workspace", owner_email="test@example.com"
                )
                session.add(workspace)
                await session.flush()
                session.add(WorkspaceQuota(workspace_id=workspace.id))
                await session.commit()
            workspace_id = workspace.id

        auth_service = AuthService(session)
        result = await session.execute(
            select(AdminUser).where(AdminUser.email == f"test_{role}@example.com")
        )
        admin = result.scalar_one_or_none()

        if not admin:
            admin = await auth_service.create_admin(
                email=f"test_{role}@example.com",
                password="testpassword123",
                name=f"Test {role.replace('_', ' ').title()}",
                role=role,
                workspace_id=workspace_id,
            )
        elif admin.workspace_id is None:
            admin.workspace_id = workspace_id
            await session.commit()

        return auth_service.create_access_token({"sub": str(admin.id)})


@pytest_asyncio.fixture(loop_scope="function")
async def client(setup_test_db):
    from app.main import app

    token = await ensure_test_admin_token()
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", timeout=30.0
    ) as ac:
        ac.headers.update({"Authorization": f"Bearer {token}"})
        yield ac


@pytest_asyncio.fixture(loop_scope="function")
async def support_client(setup_test_db):
    from app.main import app

    token = await _ensure_test_admin_with_role("support")
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", timeout=30.0
    ) as ac:
        ac.headers.update({"Authorization": f"Bearer {token}"})
        yield ac


@pytest_asyncio.fixture(loop_scope="function")
async def readonly_client(setup_test_db):
    """Клиент с legacy readonly-токеном — на защищённых маршрутах ожидаем отказ."""
    from app.main import app
    from app.modules.users.models import AdminUser
    from app.modules.auth.exports.services import AuthService

    # Create the user directly with readonly role (bypassing validate_admin_role)
    async with database.AsyncSessionLocal() as session:
        auth_service = AuthService(session)
        result = await session.execute(
            select(AdminUser).where(AdminUser.email == "test_readonly@example.com")
        )
        admin = result.scalar_one_or_none()
        if not admin:
            admin = await auth_service.create_admin(
                email="test_readonly@example.com",
                password="testpassword123",
                name="Test Readonly",
                role="readonly",
            )

        token = auth_service.create_access_token({"sub": str(admin.id)})

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", timeout=30.0
    ) as ac:
        ac.headers.update({"Authorization": f"Bearer {token}"})
        yield ac
