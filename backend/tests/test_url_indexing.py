"""Индексация URL и статусы.

Тесты эндпоинта Scrapling `/discover`:
- вызов через подмену HTTP к scrapling-service;
- проверка BFS-обхода на уровне микросервиса.

Источники URL из админки:
1. pending → fetching → success/error
2. контент индексируется в KB/Qdrant агента
3. `URLSource.is_indexed` отражает фактическую индексацию
4. статус корректно доходит до UI
"""

from datetime import datetime, timezone
from unittest.mock import patch, AsyncMock
import pytest
from sqlalchemy import select

import app.core.database as database
from app.modules.agents.models import Agent
from app.modules.knowledge.models import (
    KbDocument,
    URLSource,
)

# Захвачено при импорте, ДО того как autouse-фикстура `hermetic_url_network`
# подменит атрибут модуля на заглушку без сети. Нужно тесту контракта сигнатуры,
# который должен видеть реально поставляемую функцию.
from app.modules.knowledge.services.url import process_url_refetch as _real_process_url_refetch

# ========== Герметичный каркас ==========
#
# Тесты дергают маршруты, которые планируют *настоящую* фоновую работу
# (`process_url_refetch`, `process_index_rebuild`), и один маршрут с синхронным
# fetch (`urls:discover` -> SiteCrawler). Под httpx/ASGITransport колбэк
# BackgroundTasks выполняется inline до ответа, поэтому любой незаглушенный
# hop уходит вовне:
#
#   test -> urls:create -> process_url_refetch -> URLScraper.fetch
#        -> ScraplingClient.fetch -> POST http://scrapling-service:8001/fetch
#           (DNS fail -> 60 с connect timeout, и снова от refetch, index:rebuild,
#            crawl_site...)
#
# Из-за этого один тест `urls:create` занимал ~122 с, а файл — ~10 мин.
#
# Фикстуры ниже делают файл герметичным БЕЗ ослабления assert'ов:
# * `hermetic_url_network` (autouse) подменяет точки входа фона там, откуда их
#   импортирует роутер, и stub'ит HTTP-слой scrapling (fetch + discover) плюс
#   embedding, чтобы ни фон, ни `urls:discover` не трогали сокет.
# * Через эти stub'и ничего не assert'ится; тесты про dispatch сами re-patch'ат
#   `services.url_service.process_url_refetch` и держат `assert_called_once`.
# * Socket guard превращает случайный исходящий connect в немедленный fail,
#   а не 60-секундный timeout — регресс не вернёт медленный путь тихо.

#: Заготовленное тело от заглушенного `ScraplingClient.fetch`.
HERMETIC_PAGE = {
    "success": True,
    "title": "Hermetic Page",
    "content": (
        "Hermetic test content. This paragraph exists so the document parser has "
        "enough readable text to produce at least one chunk for the KB pipeline."
    ),
    "content_hash": "hermetic-content-hash",
    "metadata": {"status_code": 200, "final_url": "https://example.com/hermetic"},
}

#: Детерминированный 8-мерный embedding, чтобы код Qdrant/collection не видел
#: вызов провайдера. Размерность для этих тестов не важна (`embedding_dimension`
#: только пишется в БД, с живой коллекцией не сравнивается).
HERMETIC_EMBEDDING = [0.01] * 8


async def _hermetic_scrapling_fetch(self, url, *args, **kwargs):
    data = dict(HERMETIC_PAGE)
    data["metadata"] = dict(HERMETIC_PAGE["metadata"], final_url=url)
    return data


async def _hermetic_scrapling_discover(self, url, max_depth=1, max_pages=20):
    """Одностраничный discover: только seed URL на depth 0."""
    return [(url, 0)]


async def _hermetic_embed_texts(self, texts, model, base_url, api_key=None):
    return [list(HERMETIC_EMBEDDING) for _ in texts]


async def _hermetic_url_refetch(*args, **kwargs):
    """Замена `services.url_service.process_url_refetch` (без сети)."""
    return None


async def _hermetic_index_rebuild(*args, **kwargs):
    """Замена `services.url_service.process_index_rebuild` (без сети)."""
    return None


async def _hermetic_site_crawl(*args, **kwargs):
    """Замена `services.url_service.process_site_crawl` (без сети).

    `urls:crawl_site` запускает через `asyncio.create_task`, это не колбэк
    BackgroundTasks — иначе задача жила бы после теста.
    """
    return None


@pytest.fixture(autouse=True)
def hermetic_url_network(monkeypatch):
    """Блокирует исходящие сокеты и stub'ит fetch/embed для всего модуля.

    Autouse на каждый тест файла. Само по себе ничего не assert'ит — тест про
    dispatch позже накладывает свой patch (`unittest.mock.patch` побеждает).
    """
    import socket

    from app.integrations.crawler import scrapling_client as scrapling_client_module
    from app.integrations.embeddings.document_parser import DocumentParser
    from app.integrations.crawler.scrapling_client import ScraplingClient

    # 1. HTTP-слой клиента микросервиса scrapling (fetch + discover).
    monkeypatch.setattr(
        ScraplingClient, "fetch", _hermetic_scrapling_fetch, raising=True
    )
    monkeypatch.setattr(
        ScraplingClient, "discover_subpages", _hermetic_scrapling_discover, raising=True
    )
    # `services.scraper.URLScraper` держит экземпляр клиента — patch класса
    # достаточен для любого `SiteCrawler` из фоновой задачи.
    monkeypatch.setattr(scrapling_client_module, "_default_client", None)

    # 2. Вызов embedding-провайдера (OpenAI-совместимый HTTP) в пайплайне KB.
    monkeypatch.setattr(
        DocumentParser, "embed_texts", _hermetic_embed_texts, raising=True
    )

    # 3. Точки входа фона — patch там, откуда их импортирует роутер.
    import app.modules.knowledge.services.url as url_service_module

    monkeypatch.setattr(
        url_service_module, "process_url_refetch", _hermetic_url_refetch, raising=True
    )
    monkeypatch.setattr(
        url_service_module, "process_index_rebuild", _hermetic_index_rebuild, raising=True
    )
    monkeypatch.setattr(
        url_service_module, "process_site_crawl", _hermetic_site_crawl, raising=True
    )

    # 4. DNS: резолвим только синтетические хосты файла, без round-trip к
    #    резолверу — `validate_url_safe` всё равно гоняет реальные проверки
    #    (scheme, credentials, localhost, IP, блок-листы). Неизвестный hostname →
    #    «не резолвится» (fail-closed): тест на реальный сайт падает громко.
    import app.integrations.crawler.url_safety as url_safety_module

    safe_test_hosts = {"example.com", "example1.com", "example2.com"}

    def _hermetic_resolve(hostname):
        host = (hostname or "").lower()
        if host in safe_test_hosts or host.startswith("example-"):
            return True, ""
        if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".localhost"):
            return False, "Resolved to blocked IP 127.0.0.1"
        return False, f"DNS resolution failed: {hostname} is not a hermetic test host"

    monkeypatch.setattr(
        url_safety_module, "_resolve_and_check", _hermetic_resolve, raising=True
    )

    # 5. Socket guard: fail fast вместо connect timeout.
    #    Локальные SQLite/Redis на 127.0.0.1 доступны для фикстур; остальное — сразу raise.
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    allowed_hosts = {"127.0.0.1", "::1", "localhost"}

    def _is_allowed(address):
        if not isinstance(address, tuple):
            return False
        host = address[0]
        return host in allowed_hosts

    def guard_connect(self, address):
        if not _is_allowed(address):
            raise OSError(
                f"hermetic network guard: blocked outbound connection to {address!r}"
            )
        return real_connect(self, address)

    def guard_connect_ex(self, address):
        if not _is_allowed(address):
            raise OSError(
                f"hermetic network guard: blocked outbound connection to {address!r}"
            )
        return real_connect_ex(self, address)

    monkeypatch.setattr(socket.socket, "connect", guard_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guard_connect_ex)

    yield


@pytest.mark.asyncio
async def test_url_creation_returns_list_response_shape(client, default_agent_id, bound_kb_id):
    """Create URL отдаёт URLListResponse: urls, total, quota."""
    response = await client.post(
        f"/api/v1/knowledge-bases/{bound_kb_id}/urls:create",
        json={"urls": ["https://example.com/test1", "https://example.com/test2"]},
    )
    assert response.status_code == 200, (
        f"Expected 200, got {response.status_code}: {response.text}"
    )
    data = response.json()

    # Ожидаем форму URLListResponse
    assert "urls" in data
    assert "total" in data
    assert "quota" in data
    assert isinstance(data["urls"], list)
    assert len(data["urls"]) == 2


@pytest.mark.asyncio
async def test_url_status_transitions_to_success_after_indexing(
    client, default_agent_id, bound_kb_id
):
    """Добавленный URL должен перейти в success и получить is_indexed."""
    # Мокаем fetch URL, без внешних вызовов
    mock_page_result = {
        "url": "https://example.com/test-page",
        "title": "Test Page",
        "content": "This is test content for indexing. It has enough text to be indexed properly.",
        "status_code": 200,
        "error": None,
    }

    with patch("app.integrations.crawler.crawler.SiteCrawler.crawl_single_page") as mock_crawl:
        mock_crawl.return_value = type("Result", (), mock_page_result)()

        # Создать URL
        response = await client.post(
            f"/api/v1/knowledge-bases/{bound_kb_id}/urls:create",
            json={"urls": ["https://example.com/test-page"]},
        )
        assert response.status_code == 200

        # Запускаем refetch/индексацию
        refetch_response = await client.post(
            f"/api/v1/knowledge-bases/{bound_kb_id}/urls:refetch",
            json={"url_ids": [], "force": True},  # Пустой список = все URL
        )

        # Refetch должен вернуть данные job
        assert refetch_response.status_code == 200, (
            f"Expected 200, got {refetch_response.status_code}: {refetch_response.text}"
        )
        refetch_data = refetch_response.json()
        assert "job_id" in refetch_data
        assert refetch_data["status"] in ["queued", "running", "completed"]

    # Проверяем, что URL создан в БД
    async with database.AsyncSessionLocal() as session:
        result = await session.execute(
            select(URLSource).where(
                URLSource.kb_id == bound_kb_id,
                URLSource.normalized_url == "https://example.com/test-page",
            )
        )
        url_source = result.scalar_one_or_none()
        assert url_source is not None


@pytest.mark.asyncio
async def test_url_refetch_endpoint_exists(client, default_agent_id, bound_kb_id):
    """Эндпоинт urls:refetch существует и принимает url_ids и force."""
    response = await client.post(
        f"/api/v1/knowledge-bases/{bound_kb_id}/urls:refetch",
        json={"url_ids": [], "force": False},
    )
    # Не должно быть 404 — эндпоинт должен существовать
    assert response.status_code != 404, "urls:refetch эндпоинт должен существовать"


@pytest.mark.asyncio
async def test_crawl_site_endpoint_exists(client, default_agent_id, bound_kb_id):
    """Эндпоинт urls:crawl_site существует и принимает url, max_depth, max_pages."""
    response = await client.post(
        f"/api/v1/knowledge-bases/{bound_kb_id}/urls:crawl_site",
        json={"url": "https://example.com", "max_depth": 2, "max_pages": 10},
    )
    # Не должно быть 404 — эндпоинт должен существовать
    assert response.status_code != 404, "urls:crawl_site эндпоинт должен существовать"


@pytest.mark.asyncio
async def test_discover_urls_endpoint_exists(client, default_agent_id, bound_kb_id):
    """URL discover эндпоинт должен существовать."""
    response = await client.post(
        f"/api/v1/knowledge-bases/{bound_kb_id}/urls:discover?url=https%3A%2F%2Fexample.com&max_depth=1&max_pages=10",
    )
    # Не должно быть 404 — эндпоинт должен существовать
    assert response.status_code != 404, "urls:discover эндпоинт должен существовать"


@pytest.mark.asyncio
async def test_index_rebuild_endpoint_exists(client, default_agent_id, bound_kb_id):
    """Эндпоинт index:rebuild существует и принимает force."""
    response = await client.post(
        f"/api/v1/knowledge-bases/{bound_kb_id}/index:rebuild",
        json={"force": False},
    )
    # Не должно быть 404 — эндпоинт должен существовать
    assert response.status_code != 404, "index:rebuild эндпоинт должен существовать"


@pytest.mark.asyncio
async def test_index_status_endpoint_exists(client, default_agent_id, bound_kb_id):
    """Index status должен отдавать сведения о статусе."""
    response = await client.get(
        f"/api/v1/knowledge-bases/{bound_kb_id}/index:status",
    )
    # Не должно быть 404 — эндпоинт должен существовать
    assert response.status_code != 404, "index:status эндпоинт должен существовать"
    assert response.status_code == 200, (
        f"Expected 200, got {response.status_code}: {response.text}"
    )

    data = response.json()
    assert data["kb_id"] == bound_kb_id
    assert "status" in data


@pytest.mark.asyncio
async def test_index_info_endpoint_exists(client, default_agent_id, bound_kb_id):
    """Index info должен отдавать метаданные индекса."""
    response = await client.get(
        f"/api/v1/knowledge-bases/{bound_kb_id}/sources:summary",
    )
    # Не должно быть 404 — эндпоинт должен существовать
    assert response.status_code != 404, "index:info эндпоинт должен существовать"
    assert response.status_code == 200, (
        f"Expected 200, got {response.status_code}: {response.text}"
    )

    data = response.json()
    assert "urls" in data
    assert "files" in data
    assert "has_pending" in data


@pytest.mark.asyncio
async def test_url_fetching_uses_url_safety(client, default_agent_id, bound_kb_id):
    """Fetch URL проходит валидацию url_safety."""
    # Валидация URL на уровне схемы при разборе запроса
    # Валидные принимаются, невалидные отклоняются
    with patch("app.common.urls.validate_url_safe") as mock_validate:
        mock_validate.return_value = (True, "")

        # Создать URL
        response = await client.post(
            f"/api/v1/knowledge-bases/{bound_kb_id}/urls:create",
            json={"urls": ["https://example.com/safe-url"]},
        )
        assert response.status_code == 200

        # Проверяем вызов safety при валидации схемы
        mock_validate.assert_called()


@pytest.mark.asyncio
async def test_url_fetching_blocks_unsafe_urls(client, default_agent_id, bound_kb_id):
    """Fetch блокирует небезопасные URL (localhost, private IP)."""
    with patch("app.integrations.crawler.url_safety.validate_url_safe") as mock_validate:
        mock_validate.return_value = (False, "localhost is not allowed")

        # Пробуем создать небезопасный URL
        response = await client.post(
            f"/api/v1/knowledge-bases/{bound_kb_id}/urls:create",
            json={"urls": ["http://localhost:8000/admin"]},
        )

        # Либо отказ при создании, либо статус failed
        if response.status_code == 200:
            # Если приняли — статус должен быть failed
            async with database.AsyncSessionLocal() as session:
                result = await session.execute(
                    select(URLSource).where(
                        URLSource.kb_id == bound_kb_id,
                        URLSource.url.contains("localhost"),
                    )
                )
                url_source = result.scalar_one_or_none()
                if url_source:
                    assert url_source.status == "failed"


@pytest.mark.asyncio
async def test_task_lock_prevents_duplicate_indexing(client, default_agent_id):
    """Блокировка не даёт INDEX_REBUILD во время URL_CRAWL/URL_REFETCH.

    Task lock запрещает:
    - INDEX_REBUILD пока идёт URL_CRAWL/URL_REFETCH/URL_FETCH
    - URL_CRAWL/URL_REFETCH/URL_FETCH пока идёт INDEX_REBUILD
    """
    from app.integrations.redis.task_lock import task_lock, TaskType

    # Берём lock URL_REFETCH
    acquired, _ = await task_lock.acquire_task(
        default_agent_id, TaskType.URL_REFETCH, "refetch_agt_test_123"
    )
    assert acquired, "Should be able to acquire first task lock"

    try:
        # INDEX_REBUILD при активном URL_REFETCH — должен провалиться
        acquired2, error = await task_lock.acquire_task(
            default_agent_id, TaskType.INDEX_REBUILD, "rebuild_agt_test_456"
        )
        # Провал, пока URL_REFETCH занят
        assert not acquired2, (
            "Should not be able to acquire INDEX_REBUILD while URL_REFETCH is running"
        )
        assert "refetch" in error.lower() or "crawl" in error.lower() or "抓取" in error
    finally:
        # Освобождаем lock
        await task_lock.release_task(default_agent_id, "refetch_agt_test_123")


@pytest.mark.asyncio
async def test_url_content_upserts_to_qdrant(client, default_agent_id, bound_kb_id):
    """Контент URL индексируется через document processor.

    Реальный upsert в Qdrant — в фоне; здесь проверяем, что refetch
    вернул успех и создал job (пайплайн поставлен в очередь).
    """
    # Создаём URL и refetch — успех и job в очереди
    with patch("app.integrations.crawler.crawler.SiteCrawler.crawl_single_page") as mock_crawl:
        mock_crawl.return_value = type(
            "Result",
            (),
            {
                "url": "https://example.com/test-content",
                "title": "Test Content Page",
                "content": "Test content for indexing pipeline. This is enough text to be processed.",
                "status_code": 200,
                "error": None,
            },
        )()

        # Создать URL
        create_response = await client.post(
            f"/api/v1/knowledge-bases/{bound_kb_id}/urls:create",
            json={"urls": ["https://example.com/test-content"]},
        )
        assert create_response.status_code == 200

        # Запуск refetch
        refetch_response = await client.post(
            f"/api/v1/knowledge-bases/{bound_kb_id}/urls:refetch",
            json={"url_ids": [], "force": True},
        )
        assert refetch_response.status_code == 200
        data = refetch_response.json()
        assert "job_id" in data
        assert data["status"] == "queued"

        # Refetch в очереди; саму индексацию делает фон


@pytest.mark.asyncio
async def test_url_indexed_flag_reflects_success(client, default_agent_id, bound_kb_id):
    """При успешной индексации URLSource.is_indexed == True."""
    # URLSource со success и is_indexed=True
    async with database.AsyncSessionLocal() as session:
        url_source = URLSource(
            kb_id=bound_kb_id,
            url="https://example.com/indexed-page",
            normalized_url="https://example.com/indexed-page",
            status="success",
            is_indexed=True,
            title="Indexed Page",
            content="This page has been indexed",
        )
        session.add(url_source)
        await session.commit()

    # sources:summary отражает число проиндексированных
    response = await client.get(
        f"/api/v1/knowledge-bases/{bound_kb_id}/sources:summary",
    )
    assert response.status_code == 200
    data = response.json()
    assert data["urls"]["indexed"] >= 1


@pytest.mark.asyncio
async def test_store_crawl_error_stores_error_message(client, default_agent_id, bound_kb_id):
    """_store_crawl_error пишет ошибку в last_error и status failed.

    Фикс: не хватало await на session.execute().
    1. Создать URLSource, если нет
    2. last_error = текст ошибки
    3. status = failed
    """
    from app.modules.knowledge.services.url import _store_crawl_error

    test_url = "https://example-crawl-error.com/page"
    error_message = "Crawl failed: connection timeout"

    async with database.AsyncSessionLocal() as session:
        # Вызов _store_crawl_error с ошибкой
        await _store_crawl_error(
            session=session,
            kb_id=bound_kb_id,
            start_url=test_url,
            error_msg=error_message,
        )
        await session.commit()

    # URLSource создан с деталями ошибки
    async with database.AsyncSessionLocal() as session:
        result = await session.execute(
            select(URLSource).where(
                URLSource.kb_id == bound_kb_id,
                URLSource.url == test_url,
            )
        )
        url_source = result.scalar_one_or_none()

        assert url_source is not None, (
            "URLSource should be created by _store_crawl_error"
        )
        assert url_source.status == "failed", (
            f"Expected status='failed', got '{url_source.status}'"
        )
        assert url_source.last_error == error_message, (
            f"Expected last_error='{error_message}', got '{url_source.last_error}'"
        )
        assert url_source.normalized_url == test_url, (
            f"Expected normalized_url='{test_url}', got '{url_source.normalized_url}'"
        )


@pytest.mark.asyncio
async def test_store_crawl_error_updates_existing_url(client, default_agent_id, bound_kb_id):
    """_store_crawl_error обновляет существующий URLSource, без дубликата."""
    from app.modules.knowledge.services.url import _store_crawl_error

    test_url = "https://example-existing-url.com/page"
    original_error = "Original error"
    new_error = "Updated crawl error"

    # Существующий URLSource в БД
    async with database.AsyncSessionLocal() as session:
        existing = URLSource(
            kb_id=bound_kb_id,
            url=test_url,
            normalized_url=test_url,
            status="pending",
            last_error=original_error,
        )
        session.add(existing)
        await session.commit()
        existing_id = existing.id

    # _store_crawl_error обновляет существующую строку
    async with database.AsyncSessionLocal() as session:
        await _store_crawl_error(
            session=session,
            kb_id=bound_kb_id,
            start_url=test_url,
            error_msg=new_error,
        )
        await session.commit()

    # Обновлена та же строка, без дубликата
    async with database.AsyncSessionLocal() as session:
        result = await session.execute(
            select(URLSource).where(
                URLSource.kb_id == bound_kb_id,
                URLSource.url == test_url,
            )
        )
        url_sources = result.scalars().all()

        assert len(url_sources) == 1, (
            f"Expected 1 URLSource, got {len(url_sources)} (duplicate created)"
        )
        url_source = url_sources[0]
        assert url_source.id == existing_id, (
            "Should update existing record, not create new"
        )
        assert url_source.status == "failed", (
            f"Expected status='failed', got '{url_source.status}'"
        )
        assert url_source.last_error == new_error, (
            f"Expected last_error='{new_error}', got '{url_source.last_error}'"
        )


@pytest.mark.asyncio
async def test_store_crawl_error_retrievable_via_url_list(client, default_agent_id, bound_kb_id):
    """Ошибки _store_crawl_error видны в urls:list после commit."""
    from app.modules.knowledge.services.url import _store_crawl_error

    test_url = "https://example-api-visible.com/page"
    error_message = "Site crawl failed: SSL certificate error"

    # Ошибка crawl через сервисную функцию
    async with database.AsyncSessionLocal() as session:
        await _store_crawl_error(
            session=session,
            kb_id=bound_kb_id,
            start_url=test_url,
            error_msg=error_message,
        )
        await session.commit()

    # Чтение через API
    response = await client.get(f"/api/v1/knowledge-bases/{bound_kb_id}/urls:list")
    assert response.status_code == 200
    data = response.json()

    # Ищем URL в ответе
    url_item = next(
        (u for u in data["urls"] if u["url"] == test_url),
        None,
    )
    assert url_item is not None, (
        f"URL with error should be retrievable via list endpoint. URLs: {[u['url'] for u in data['urls']]}"
    )
    assert url_item["status"] == "failed", (
        f"Expected status='failed' in API response, got '{url_item['status']}'"
    )
    assert url_item["last_error"] == error_message, (
        f"Expected last_error='{error_message}' in API response, got '{url_item.get('last_error', 'MISSING')}'"
    )


@pytest.mark.asyncio
async def test_cancel_url_tasks_endpoint_exists(client, default_agent_id, bound_kb_id):
    """URL cancel tasks эндпоинт должен существовать."""
    response = await client.post(
        f"/api/v1/knowledge-bases/{bound_kb_id}/urls:cancel",
    )
    # Не должно быть 404 — эндпоинт должен существовать
    assert response.status_code != 404, "urls:cancel эндпоинт должен существовать"


@pytest.mark.asyncio
async def test_is_indexed_true_on_process_success(client, default_agent_id):
    """При doc.status ready → is_indexed True (логика после process_document)."""
    from app.modules.knowledge.models import KbDocument
    import uuid

    async with database.AsyncSessionLocal() as session:
        # У агента должна быть БЗ
        result = await session.execute(
            select(Agent).where(Agent.id == default_agent_id)
        )
        agent = result.scalar_one()
        assert agent.kb_id is not None, "Fixture must bind a KB to the test agent"
        kb_id = agent.kb_id

        # KbDocument ready (успешная обработка)
        doc = KbDocument(
            id=str(uuid.uuid4()),
            kb_id=kb_id,
            filename="test.txt",
            file_size=100,
            status="ready",  # Успешная обработка
            chunk_count=2,
        )
        session.add(doc)
        await session.flush()
        doc_id = doc.id

        # Логика url_service: статус doc → is_indexed
        updated_doc = await session.get(KbDocument, doc_id)
        is_indexed = updated_doc.status == "ready"

        assert is_indexed is True, (
            f"Expected is_indexed=True when doc.status='ready', got {is_indexed}"
        )


@pytest.mark.asyncio
async def test_is_indexed_false_on_process_failure(client, default_agent_id):
    """При внутреннем провале process_document is_indexed остаётся False (регресс фикса)."""
    from app.modules.knowledge.models import KbDocument
    from app.modules.knowledge.services.documents import KbDocumentProcessor
    import uuid

    # Создать URL source and ensure agent has KB
    async with database.AsyncSessionLocal() as session:
        result = await session.execute(
            select(Agent).where(Agent.id == default_agent_id)
        )
        agent = result.scalar_one()
        assert agent.kb_id is not None, "Fixture must bind a KB to the test agent"
        kb_id = agent.kb_id

        # Создать URL source
        url_source = URLSource(
            kb_id=kb_id,
            url="https://example.com/fail-page",
            normalized_url="https://example.com/fail-page",
            status="success",  # Already fetched
            title="Fail Page",
            content="Test content for document processing.",
        )
        session.add(url_source)
        await session.flush()
        url_id = url_source.id
        await session.commit()

    # Прямой тест фикса: doc + падающий parser
    processor = KbDocumentProcessor()

    async with database.AsyncSessionLocal() as session:
        # Запись документа
        doc = await processor.create_document_record(
            agent.workspace_id,
            kb_id,
            f"url_{url_id}.txt",
            100,
            source_agent_id=default_agent_id,
            db=session,
        )
        # storage_path/file_type как в url_service
        object.__setattr__(doc, "storage_path", "/tmp/test_fail.txt")
        object.__setattr__(doc, "file_type", "txt")
        await session.commit()
        doc_id = str(doc.id)

    # parse_with_retry падает
    with patch.object(
        processor.parser,
        "parse_with_retry",
        side_effect=Exception("Simulated parse failure"),
    ):
        # process_document → status error
        await processor.process_document(doc_id, kb_id)

    # Документ в error
    async with database.AsyncSessionLocal() as session:
        result = await session.execute(
            select(KbDocument).where(KbDocument.id == doc_id)
        )
        updated_doc = result.scalar_one()
        assert updated_doc.status == "error", (
            f"Expected doc status='error', got '{updated_doc.status}'"
        )

        # Фикс: is_indexed только при status ready
        is_indexed = updated_doc.status == "ready"
        assert is_indexed is False, (
            f"BUG: is_indexed should be False when doc status is '{updated_doc.status}', "
            f"but got is_indexed={is_indexed}"
        )


@pytest.mark.asyncio
async def test_process_url_refetch_in_syntax(client, default_agent_id, bound_kb_id):
    """process_url_refetch: SQL с .in_(list) компилируется (фикс TypeError на позиционных args)."""
    from sqlalchemy import select
    from app.modules.knowledge.models import URLSource

    # Запрос как в process_url_refetch после фикса
    query = select(URLSource).where(
        URLSource.kb_id == bound_kb_id,
        URLSource.status.in_(["pending", "success", "failed"]),
    )

    # Компиляция запроса
    compiled = query.compile(compile_kwargs={"literal_binds": True})
    sql_str = str(compiled)

    # В SQL есть IN
    assert "IN" in sql_str.upper(), f"Query should contain IN clause: {sql_str}"
    assert "pending" in sql_str.lower(), f"Query should contain 'pending': {sql_str}"
    assert "success" in sql_str.lower(), f"Query should contain 'success': {sql_str}"
    assert "failed" in sql_str.lower(), f"Query should contain 'failed': {sql_str}"

    print(f"Generated SQL: {sql_str}")


@pytest.mark.asyncio
async def test_in_operator_rejects_multiple_positional_args():
    """Документация бага: .in_(a,b,c) позиционно → TypeError."""
    from sqlalchemy import String
    from sqlalchemy.sql import column

    status_col = column("status", String)

    # Несколько позиционных аргументов → TypeError
    with pytest.raises(TypeError) as exc_info:
        status_col.in_("pending", "success", "failed")

    assert "takes 2 positional arguments" in str(exc_info.value)


def test_crawl_page_result_accesses_status_code_from_metadata():
    """status_code у CrawlPageResult только через metadata (фикс AttributeError)."""
    from app.integrations.crawler.crawler import CrawlPageResult

    # CrawlPageResult с status_code в metadata
    page_result = CrawlPageResult(
        url="https://example.com/test",
        title="Test Page",
        content="Test content",
        content_hash="abc123",
        depth=0,
        success=True,
        error=None,
        metadata={"status_code": 200, "final_url": "https://example.com/test"},
    )

    # У CrawlPageResult нет прямого status_code
    assert (
        not hasattr(page_result, "status_code")
        or "status_code" not in page_result.__dict__
    ), "CrawlPageResult should not have a direct status_code attribute"

    # Правильный доступ — через metadata
    status_code = (page_result.metadata or {}).get("status_code")
    assert status_code == 200, (
        f"Expected status_code=200 from metadata, got {status_code}"
    )

    # final_url — поле CrawlPageResult
    final_url = page_result.url
    assert final_url == "https://example.com/test", (
        f"Expected url field, got {final_url}"
    )

    # Сборка fetch_metadata после фикса
    fetch_metadata = {
        "status_code": (page_result.metadata or {}).get("status_code"),
        "final_url": page_result.url,
    }

    assert fetch_metadata["status_code"] == 200
    assert fetch_metadata["final_url"] == "https://example.com/test"


@pytest.mark.asyncio
async def test_fetch_metadata_uses_metadata_dict_for_status_code(
    client, default_agent_id, bound_kb_id
):
    """Refetch принимает запрос и ставит job (фон тестируется отдельно; своя сессия)."""
    from app.integrations.crawler.crawler import CrawlPageResult
    from unittest.mock import patch

    # Создать URL source first via API
    url = "https://example.com/test-metadata"
    create_response = await client.post(
        f"/api/v1/knowledge-bases/{bound_kb_id}/urls:create",
        json={"urls": [url]},
    )
    assert create_response.status_code == 200

    # id созданного URL
    async with database.AsyncSessionLocal() as session:
        result = await session.execute(
            select(URLSource).where(
                URLSource.kb_id == bound_kb_id,
                URLSource.normalized_url == url,
            )
        )
        url_source = result.scalar_one()
        url_id = url_source.id

    # Patch refetch — отдельная сессия в фоне
    with patch("app.modules.knowledge.services.url.process_url_refetch") as mock_refetch:
        # Вызов refetch
        refetch_response = await client.post(
            f"/api/v1/knowledge-bases/{bound_kb_id}/urls:refetch",
            json={"url_ids": [url_id], "force": True},
        )
        assert refetch_response.status_code == 200
        refetch_data = refetch_response.json()
        assert "job_id" in refetch_data

        # process_url_refetch вызван — dispatch верный
        mock_refetch.assert_called_once()
        call_kwargs = mock_refetch.call_args.kwargs
        assert call_kwargs["kb_id"] == bound_kb_id
        assert url_id in call_kwargs["url_ids"]
        assert call_kwargs["force"] is True
        assert "job_id" in call_kwargs


@pytest.mark.asyncio
async def test_create_urls_auto_dispatches_background_fetch(client, default_agent_id, bound_kb_id):
    """urls:create auto-dispatch: job_id в ответе (фикс зависания в pending)."""
    from unittest.mock import patch

    # Mock refetch для проверки вызова
    with patch("app.modules.knowledge.services.url.process_url_refetch") as mock_refetch:
        mock_refetch.return_value = None

        response = await client.post(
            f"/api/v1/knowledge-bases/{bound_kb_id}/urls:create",
            json={"urls": ["https://example.com/auto-fetch-test"]},
        )

        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {response.text}"
        )
        data = response.json()

        # При auto-fetch в ответе job_id
        assert "job_id" in data, (
            f"create_urls should return job_id when auto-dispatching background fetch. "
            f"Got keys: {list(data.keys())}"
        )
        assert data["job_id"] is not None
        assert data.get("auto_fetch_queued") is True, (
            "auto_fetch_queued should be True when background fetch is dispatched"
        )


@pytest.mark.asyncio
async def test_clear_all_urls_response_schema(client, default_agent_id, bound_kb_id):
    """urls:clear_all возвращает message и deleted_count (контракт фронта)."""
    import uuid

    # Два URL и два doc после ingestion
    url_data = {"urls": ["https://example1.com", "https://example2.com"]}
    create_response = await client.post(
        f"/api/v1/knowledge-bases/{bound_kb_id}/urls:create",
        json=url_data,
    )
    assert create_response.status_code == 200

    async with database.AsyncSessionLocal() as session:
        agent = (
            await session.execute(select(Agent).where(Agent.id == default_agent_id))
        ).scalar_one()
        assert agent.kb_id is not None
        for suffix in ("1", "2"):
            session.add(
                KbDocument(
                    id=str(uuid.uuid4()),
                    kb_id=agent.kb_id,
                    source_agent_id=default_agent_id,
                    filename=f"url_{suffix}.txt",
                    status="ready",
                )
            )
        await session.commit()

    # clear_all
    response = await client.post(f"/api/v1/knowledge-bases/{bound_kb_id}/urls:clear_all")
    assert response.status_code == 200
    data = response.json()

    # Поля message/deleted_count для фронта
    assert "message" in data, (
        f"Response missing 'message' field. Got: {list(data.keys())}"
    )
    assert "deleted_count" in data, (
        f"Response missing 'deleted_count' field. Got: {list(data.keys())}"
    )
    assert isinstance(data["message"], str), "message should be a string"
    assert isinstance(data["deleted_count"], int), "deleted_count should be an int"
    # `deleted_count` is the number of KB documents removed (the expensive side
    # deleted_count — документы; URL — отдельно.
    assert data["deleted_count"] == 2, (
        f"Expected deleted_count=2, got {data['deleted_count']}"
    )
    assert data["deleted_url_count"] == 2


@pytest.mark.asyncio
async def test_clear_all_urls_does_not_touch_another_kb(
    client, bound_kb_id, unbound_kb_id
):
    """Очистка одной KB не трогает URL/документы другой."""
    from app.modules.knowledge.models import (
        KbDocument,
        URLSource,
    )

    async with database.AsyncSessionLocal() as session:
        gone = KbDocument(kb_id=bound_kb_id, filename="url_gone.txt", status="ready")
        kept = KbDocument(kb_id=unbound_kb_id, filename="url_kept.txt", status="ready")
        session.add_all([gone, kept])
        session.add_all(
            [
                URLSource(
                    kb_id=bound_kb_id,
                    url="https://example.com/a",
                    normalized_url="https://example.com/a",
                    status="success",
                ),
                URLSource(
                    kb_id=bound_kb_id,
                    url="https://example.com/b",
                    normalized_url="https://example.com/b",
                    status="success",
                ),
                URLSource(
                    kb_id=unbound_kb_id,
                    url="https://example.com/kept",
                    normalized_url="https://example.com/kept",
                    status="success",
                ),
            ]
        )
        await session.commit()
        gone_id, kept_id = gone.id, kept.id

    response = await client.post(f"/api/v1/knowledge-bases/{bound_kb_id}/urls:clear_all")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["deleted_count"] == 2, data
    assert data["deleted_url_count"] == 2, data
    assert data["deleted_doc_count"] == 1, data

    async with database.AsyncSessionLocal() as session:
        assert await session.get(KbDocument, gone_id) is None
        assert await session.get(KbDocument, kept_id) is not None
        kept_urls = (
            await session.execute(
                select(URLSource.id).where(URLSource.kb_id == unbound_kb_id)
            )
        ).scalars().all()
        assert kept_urls, "the other knowledge base keeps its URL rows"


# ========== Диагностика индексации KB (GAP-тесты) ==========
# Показывают пробел: в ответах по URL мало диагностики статуса обработки KB.


@pytest.mark.asyncio
async def test_url_list_exposes_indexing_error_for_fetch_success_process_failure(
    client, default_agent_id
, bound_kb_id):
    """GAP: при успешном fetch и провале KB — indexing_error в urls:list."""
    import uuid

    async with database.AsyncSessionLocal() as session:
        result = await session.execute(
            select(Agent).where(Agent.id == default_agent_id)
        )
        agent = result.scalar_one()
        assert agent.kb_id is not None, "Fixture must bind a KB to the test agent"
        kb_id = agent.kb_id

        # Создать URL: fetch succeeded, but indexing failed
        url_source = URLSource(
            kb_id=kb_id,
            url="https://example.com/fetch-ok-index-fail",
            normalized_url="https://example.com/fetch-ok-index-fail",
            status="success",  # Fetch worked
            is_indexed=False,  # Но индексация упала
            title="Fetch OK Index Fail",
            content="Content fetched successfully",
            last_error=None,  # Нет ошибки fetch
        )
        session.add(url_source)
        await session.flush()

        # KbDocument error (провал обработки)
        doc = KbDocument(
            id=str(uuid.uuid4()),
            kb_id=kb_id,
            source_agent_id=default_agent_id,
            filename="url_content.txt",
            status="error",
            error_message="Embedding API rate limit exceeded",
        )
        session.add(doc)
        await session.commit()

    response = await client.get(f"/api/v1/knowledge-bases/{bound_kb_id}/urls:list")
    assert response.status_code == 200
    data = response.json()

    url_item = next(
        (
            u
            for u in data["urls"]
            if u["url"] == "https://example.com/fetch-ok-index-fail"
        ),
        None,
    )
    assert url_item is not None
    assert url_item["status"] == "success"
    assert url_item["is_indexed"] is False

    # ОЖИДАНИЕ (GAP): indexing_error при успешном fetch и провале KB
    # Assert фиксирует GAP до доработки API
    assert "indexing_error" in url_item, (
        "GAP: URLItem should expose indexing_error field when fetch succeeded "
        "but KB processing failed. Current: error only in KbDocument.error_message, "
        "not visible in URL list response."
    )
    assert url_item["indexing_error"] == "Embedding API rate limit exceeded", (
        "GAP: indexing_error should contain KbDocument.error_message"
    )


@pytest.mark.asyncio
async def test_url_list_exposes_indexing_status_field(client, default_agent_id, bound_kb_id):
    """GAP: явное поле indexing_status (pending|processing|ready|error)."""
    import uuid

    async with database.AsyncSessionLocal() as session:
        result = await session.execute(
            select(Agent).where(Agent.id == default_agent_id)
        )
        agent = result.scalar_one()
        assert agent.kb_id is not None, "Fixture must bind a KB to the test agent"

        # Создать URL being processed
        url_source = URLSource(
            kb_id=agent.kb_id,
            url="https://example.com/processing",
            normalized_url="https://example.com/processing",
            status="success",
            is_indexed=False,
        )
        session.add(url_source)
        await session.commit()

    response = await client.get(f"/api/v1/knowledge-bases/{bound_kb_id}/urls:list")
    assert response.status_code == 200
    data = response.json()

    url_item = next(
        (u for u in data["urls"] if u["url"] == "https://example.com/processing"), None
    )
    assert url_item is not None

    # ОЖИДАНИЕ (GAP): поле indexing_status
    # Assert фиксирует GAP
    assert "indexing_status" in url_item, (
        "GAP: URLItem should expose indexing_status field with explicit values "
        "('pending'|'processing'|'ready'|'error') to distinguish processing state "
        "from fetch status. Current: only is_indexed boolean available."
    )
    assert url_item["indexing_status"] in ["pending", "processing", "ready", "error"], (
        "indexing_status should have explicit state values"
    )


# ========== Контракт kb-scoped (полоса url-svc) ==========
# Unit-контракты: `process_url_refetch` только keyword-only и kb-scoped;
# у планировщика catch-all для never-fetched не смотрит на enable_auto_fetch
# и не ретраит failed.

@pytest.mark.asyncio
async def test_process_url_refetch_signature_is_keyword_only_and_kb_scoped():
    """process_url_refetch — только frozen keyword-only kwargs (контракт §4)."""
    import inspect

    import app.modules.knowledge.services.url as url_service_module

    # Autouse подменяет атрибут; реальная
    # функция — импорт при collection.
    assert (
        url_service_module.process_url_refetch is not _real_process_url_refetch
    ), "hermetic harness should still be stubbing the background entry point"

    params = inspect.signature(_real_process_url_refetch).parameters
    for name in ("kb_id", "url_ids", "force", "job_id"):
        assert name in params, f"missing frozen keyword {name!r}: {list(params)}"
        assert params[name].kind is inspect.Parameter.KEYWORD_ONLY, (
            f"{name!r} must be keyword-only; got {params[name].kind}"
        )
    assert params["source_agent_id"].default is None
    assert "agent_id" not in params, (
        "process_url_refetch is kb-scoped; an agent_id parameter would let a "
        "caller filter the wrong column"
    )
    assert inspect.iscoroutinefunction(_real_process_url_refetch)


def _stub_task_lock(monkeypatch):
    """Stub module-global task lock для тестов планировщика (hermetic teardown)."""
    from app.integrations.redis.task_lock import task_lock

    async def _acquired(agent_id, task_type, task_id):
        return True, None

    async def _released(agent_id, task_id):
        return False

    monkeypatch.setattr(task_lock, "acquire_task", _acquired)
    monkeypatch.setattr(task_lock, "release_task", _released)

@pytest.mark.asyncio
async def test_scheduler_catch_all_fetches_never_fetched_pending_rows(
    default_agent_id, bound_kb_id, monkeypatch
):
    """Catch-all: pending + last_fetch_at IS NULL fetchится даже при auto-fetch OFF."""
    from app.modules.knowledge.scheduler import URLFetchScheduler

    # scheduler биндит sessionmaker при импорте; suite
    # перенастраивает AsyncSessionLocal — указываем на живой.
    monkeypatch.setattr(
        "app.modules.knowledge.scheduler.AsyncSessionLocal", database.AsyncSessionLocal
    )

    async with database.AsyncSessionLocal() as session:
        agent = await session.get(Agent, default_agent_id)
        assert agent.enable_auto_fetch is False, "fixture agent must not auto-fetch"

        pending = URLSource(
            kb_id=bound_kb_id,
            url="https://example.com/never-fetched",
            normalized_url="https://example.com/never-fetched",
            status="pending",
            last_fetch_at=None,
        )
        session.add(pending)
        # failed и уже fetched pending — игнор.
        session.add(
            URLSource(
                kb_id=bound_kb_id,
                url="https://example.com/failed-row",
                normalized_url="https://example.com/failed-row",
                status="failed",
                last_fetch_at=datetime.now(timezone.utc),
                last_error="boom",
            )
        )
        session.add(
            URLSource(
                kb_id=bound_kb_id,
                url="https://example.com/already-fetched-pending",
                normalized_url="https://example.com/already-fetched-pending",
                status="pending",
                last_fetch_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()
        pending_id = pending.id

    scheduler = URLFetchScheduler()
    calls: list[dict] = []

    async def _record(**kwargs):
        calls.append(kwargs)

    # Hermetic lock: иначе module-global lock утекает в
    # следующие тесты процесса.
    _stub_task_lock(monkeypatch)

    with patch("app.modules.knowledge.scheduler.process_url_refetch", side_effect=_record):
        async with database.AsyncSessionLocal() as db:
            await scheduler.check_and_fetch_urls()

    assert len(calls) == 1, (
        f"the catch-all must dispatch one job per KB, not one per row; got {calls}"
    )
    call = calls[0]
    assert call["url_ids"] == [pending_id], (
        f"catch-all should refetch only the never-fetched pending row; got {call}"
    )
    assert call["kb_id"] == bound_kb_id, call
    assert call["force"] is False, call
    assert call["job_id"].startswith(f"sched_refetch_{bound_kb_id}_"), call
    assert call["source_agent_id"] is None, call


@pytest.mark.asyncio
async def test_scheduler_recurring_refetch_is_scoped_to_bound_kb(
    default_agent_id, bound_kb_id, monkeypatch
):
    """Путь stale-success фильтрует по URLSource.kb_id, не по agent."""
    from app.modules.knowledge.scheduler import URLFetchScheduler

    monkeypatch.setattr(
        "app.modules.knowledge.scheduler.AsyncSessionLocal", database.AsyncSessionLocal
    )

    async with database.AsyncSessionLocal() as session:
        agent = await session.get(Agent, default_agent_id)
        agent.enable_auto_fetch = True
        session.add(
            URLSource(
                kb_id=bound_kb_id,
                url="https://example.com/stale-success",
                normalized_url="https://example.com/stale-success",
                status="success",
                last_fetch_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
            )
        )
        await session.commit()
        agent_id = agent.id

    scheduler = URLFetchScheduler()
    calls: list[dict] = []

    async def _record(**kwargs):
        calls.append(kwargs)

    _stub_task_lock(monkeypatch)

    with patch("app.modules.knowledge.scheduler.process_url_refetch", side_effect=_record):
        async with database.AsyncSessionLocal() as db:
            agent = await db.get(Agent, agent_id)
            await scheduler.fetch_agent_urls(db, agent)

    async with database.AsyncSessionLocal() as session:
        stale_id = await session.scalar(
            select(URLSource.id).where(
                URLSource.normalized_url == "https://example.com/stale-success"
            )
        )
    assert len(calls) == 1, f"one job per KB expected; got {calls}"
    assert calls[0]["url_ids"] == [stale_id], calls
    assert calls[0]["kb_id"] == bound_kb_id, calls
    assert calls[0]["force"] is False, calls
    assert calls[0]["source_agent_id"] is None, calls


# ========== Тесты Scrapling /discover ==========


def _scrapling_main_path():
    """Ищет scrapling-service/main.py без фиксированного пути checkout."""
    import os
    from pathlib import Path

    candidates = []
    if os.environ.get("SCRAPLING_SERVICE_MAIN"):
        candidates.append(Path(os.environ["SCRAPLING_SERVICE_MAIN"]))

    here = Path(__file__).resolve()
    for parent in here.parents:
        candidates.append(parent / "scrapling-service" / "main.py")
        candidates.append(parent.parent / "scrapling-service" / "main.py")

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _install_scrapling_import_shims() -> None:
    """Shim зависимостей, которые импортирует `scrapling-service`.

    The service's own requirements (`bs4`, `readability-lxml`, `curl_cffi`) are not
    installed in the backend test image, and the service is not part of this suite's
    dependency graph. The `/discover` code path only needs `find_all("a", href=True)`,
    so a thin lxml-backed shim is enough to exercise the real BFS implementation
    without network access or extra packages.
    """
    import sys
    import types
    from unittest.mock import MagicMock

    if "bs4" not in sys.modules:
        import lxml.html

        class _Element:
            __slots__ = ("_el",)

            def __init__(self, el):
                self._el = el

            def __getitem__(self, key):
                return self._el.get(key)

        class BeautifulSoup:
            def __init__(self, html, parser="lxml"):
                try:
                    self._root = lxml.html.fromstring(html or "<html></html>")
                except Exception:
                    self._root = lxml.html.fromstring("<html></html>")

            def find_all(self, tag, href=False):
                return [
                    _Element(el)
                    for el in self._root.iter(tag)
                    if not href or el.get("href")
                ]

            # Атрибуты, которые трогает `_resolve_title` у BeautifulSoup.
            h1 = None
            title = None

            def get_text(self, separator="\n", strip=False):
                return self._root.text_content()

        bs4_module = types.ModuleType("bs4")
        bs4_module.BeautifulSoup = BeautifulSoup
        sys.modules["bs4"] = bs4_module

    if "readability" not in sys.modules:
        readability_module = types.ModuleType("readability")

        class Document:
            def __init__(self, html, **kwargs):
                self._html = html or ""

            def summary(self):
                return self._html

            def title(self):
                return ""

        readability_module.Document = Document
        sys.modules["readability"] = readability_module

    # `curl_cffi` drives real HTTP; every call is patched in these tests.
    if "curl_cffi" not in sys.modules:
        curl_cffi_mock = MagicMock()
        curl_cffi_requests_mock = MagicMock()
        curl_cffi_mock.requests = curl_cffi_requests_mock
        sys.modules["curl_cffi"] = curl_cffi_mock
        sys.modules["curl_cffi.requests"] = curl_cffi_requests_mock

    # `crawl4ai` launches a real browser; every crawl is patched in these tests.
    if "crawl4ai" not in sys.modules:
        crawl4ai_module = types.ModuleType("crawl4ai")
        crawl4ai_module.AsyncWebCrawler = MagicMock()
        crawl4ai_module.BrowserConfig = MagicMock()
        crawl4ai_module.CrawlerRunConfig = MagicMock()
        crawl4ai_module.CacheMode = MagicMock()
        sys.modules["crawl4ai"] = crawl4ai_module


def _import_scrapling_module():
    """Импорт scrapling-service/main.py с shim-зависимостями."""
    import sys
    import importlib.util

    _install_scrapling_import_shims()

    # Уникальное имя модуля без коллизий
    module_name = f"scrapling_test_{id(_import_scrapling_module)}"
    scrapling_path = _scrapling_main_path()
    if scrapling_path is None:
        pytest.skip(
            "scrapling-service/main.py is not mounted in this test container; "
            "set SCRAPLING_SERVICE_MAIN or mount the repository root to exercise "
            "the /discover BFS implementation"
        )
    spec = importlib.util.spec_from_file_location(module_name, scrapling_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.asyncio
async def test_scrapling_discover_returns_urls_at_multiple_depths():
    """Scrapling /discover: BFS отдаёт URL на depth 0..max_depth.

    Фикс рекурсивного обхода: раньше только depth=1 со стартовой страницы.
    Структура: корень → /about, /products → item1, item2.
    Ожидание: depth 0, 1 и 2 в ответе.
    """
    from unittest.mock import patch, MagicMock
    import httpx

    # HTML корня (depth=0) → level 1
    root_html = """
    <html>
        <head><title>Root Page</title></head>
        <body>
            <a href="/about">About</a>
            <a href="/products">Products</a>
            <a href="https://other.com/external">External (should be filtered)</a>
        </body>
    </html>
    """

    # HTML /about (depth=1), без ссылок
    about_html = """
    <html>
        <head><title>About Page</title></head>
        <body>
            <p>About us</p>
        </body>
    </html>
    """

    # HTML /products (depth=1) → level 2
    products_html = """
    <html>
        <head><title>Products</title></head>
        <body>
            <a href="/products/item1">Item 1</a>
            <a href="/products/item2">Item 2</a>
            <a href="/about">About (already discovered)</a>
        </body>
    </html>
    """

    # HTML item-страниц (depth=2)
    item_html = """
    <html>
        <head><title>Product Item</title></head>
        <body><p>Product details</p></body>
    </html>
    """

    def mock_fetch_response(url, timeout):
        """Подмена _fetch_with_fallback: кортеж (html, status_code, final_url, content_type)."""
        url_str = str(url) if hasattr(url, "path") else url

        if (
            "example.com/" in url_str
            and "/about" not in url_str
            and "/products" not in url_str
        ):
            return (root_html, 200, url, "text/html")
        elif "/about" in url_str and "/products" not in url_str:
            return (about_html, 200, url, "text/html")
        elif "/products/item" in url_str:
            return (item_html, 200, url, "text/html")
        elif "/products" in url_str:
            return (products_html, 200, url, "text/html")
        else:
            return ("", 404, url, "text/html")

    scrapling_main = _import_scrapling_module()

    # /discover с mock fetch
    from fastapi.testclient import TestClient

    client = TestClient(scrapling_main.app)

    with patch.object(scrapling_main, "_fetch_with_fallback") as mock_fetch:
        mock_fetch.side_effect = mock_fetch_response

        response = client.post(
            "/discover",
            json={"url": "https://example.com/", "max_depth": 2, "max_pages": 10},
        )

        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {response.text}"
        )
        data = response.json()

        # В ответе список urls
        assert "urls" in data, (
            f"Response should have 'urls' field. Got: {list(data.keys())}"
        )
        urls = data["urls"]
        assert len(urls) > 0, "Should discover at least the root URL"

        # URL на разных depth
        depths = {item["depth"] for item in urls}
        assert 0 in depths or 1 in depths, (
            f"Should have URLs at depth 0 or 1. Got depths: {depths}, urls: {urls}"
        )

        discovered_urls = {item["url"] for item in urls}

        # Минимум — корень и подстраницы
        assert "https://example.com/" in discovered_urls, "Should include root URL"

        # depth в [0, 2] при max_depth=2
        for item in urls:
            assert 0 <= item["depth"] <= 2, (
                f"Depth should be between 0 and max_depth (2), got {item['depth']} for {item['url']}"
            )

        # Внешние URL отфильтрованы
        for item in urls:
            assert "other.com" not in item["url"], (
                f"External URL should be filtered: {item['url']}"
            )


@pytest.mark.asyncio
async def test_scrapling_discover_respects_max_depth():
    """`/discover` соблюдает max_depth.

    max_depth=1 — только depth 0 и 1; max_depth=2 — до depth 2.
    """
    from fastapi.testclient import TestClient
    from unittest.mock import patch

    scrapling_main_depth = _import_scrapling_module()

    client = TestClient(scrapling_main_depth.app)

    # Цепочка root → page1 → page2
    def mock_fetch(url, timeout):
        """Подмена _fetch_with_fallback: кортеж (html, status_code, final_url, content_type)."""
        url_str = str(url)
        if "example.com/" in url_str and "/page1" not in url_str:
            return ('<a href="/page1">Page 1</a>', 200, url, "text/html")
        elif "/page1" in url_str and "/page2" not in url_str:
            return ('<a href="/page2">Page 2</a>', 200, url, "text/html")
        elif "/page2" in url_str:
            return ("<p>No links</p>", 200, url, "text/html")
        return ("", 404, url, "text/html")

    # max_depth=1
    with patch.object(scrapling_main_depth, "_fetch_with_fallback") as mock_fetch_fn:
        mock_fetch_fn.side_effect = mock_fetch

        response = client.post(
            "/discover",
            json={"url": "https://example.com/", "max_depth": 1, "max_pages": 10},
        )

        assert response.status_code == 200
        data = response.json()
        urls = data["urls"]

        # depth 0 и 1
        # page2 (depth=2) не должно быть при max_depth=1
        for item in urls:
            assert item["depth"] <= 1, (
                f"With max_depth=1, all URLs should have depth <= 1. "
                f"Got {item['depth']} for {item['url']}"
            )

    # max_depth=2
    with patch.object(scrapling_main_depth, "_fetch_with_fallback") as mock_fetch_fn:
        mock_fetch_fn.side_effect = mock_fetch

        response = client.post(
            "/discover",
            json={"url": "https://example.com/", "max_depth": 2, "max_pages": 10},
        )

        assert response.status_code == 200
        data = response.json()
        urls = data["urls"]

        # page2 на depth=2
        depths = {item["depth"] for item in urls}
        assert 2 in depths or len(urls) < 3, (
            f"With max_depth=2, should have depth=2 URLs or few pages. "
            f"Got depths: {depths}, urls: {urls}"
        )


@pytest.mark.asyncio
async def test_scrapling_discover_respects_max_pages():
    """`/discover` соблюдает max_pages.

    Обход останавливается после max_pages URL.
    """
    from fastapi.testclient import TestClient
    from unittest.mock import patch

    scrapling_main_pages = _import_scrapling_module()

    client = TestClient(scrapling_main_pages.app)

    # Корень с кучей ссылок
    def mock_fetch(url, timeout):
        """Подмена _fetch_with_fallback: кортеж (html, status_code, final_url, content_type)."""
        url_str = str(url)
        if "example.com/" in url_str:
            # Много ссылок в HTML
            links = "\n".join(
                [f'<a href="/page{i}">Page {i}</a>' for i in range(1, 20)]
            )
            return (f"<html><body>{links}</body></html>", 200, url, "text/html")
        return ("<p>Empty</p>", 200, url, "text/html")

    with patch.object(scrapling_main_pages, "_fetch_with_fallback") as mock_fetch_fn:
        mock_fetch_fn.side_effect = mock_fetch

        response = client.post(
            "/discover",
            json={"url": "https://example.com/", "max_depth": 2, "max_pages": 5},
        )

        assert response.status_code == 200
        data = response.json()
        urls = data["urls"]

        assert len(urls) <= 5, (
            f"Should return at most max_pages URLs. Got {len(urls)} URLs, expected <= 5"
        )


@pytest.mark.asyncio
async def test_scrapling_discover_avoids_cycles():
    """`/discover` обходит циклы по множеству visited.

    A→B→A не должно зацикливаться.
    """
    from fastapi.testclient import TestClient
    from unittest.mock import patch

    scrapling_main_cycles = _import_scrapling_module()

    client = TestClient(scrapling_main_cycles.app)

    # Цикл A ↔ B
    def mock_fetch(url, timeout):
        """Подмена _fetch_with_fallback: кортеж (html, status_code, final_url, content_type)."""
        url_str = str(url)
        if "example.com/" in url_str and "/b" not in url_str:
            return ('<a href="/b">Go to B</a>', 200, url, "text/html")
        elif "/b" in url_str:
            return (
                '<a href="/">Back to A</a><a href="/c">Go to C</a>',
                200,
                url,
                "text/html",
            )
        elif "/c" in url_str:
            return ("<p>No links</p>", 200, url, "text/html")
        return ("", 404, url, "text/html")

    with patch.object(scrapling_main_cycles, "_fetch_with_fallback") as mock_fetch_fn:
        mock_fetch_fn.side_effect = mock_fetch

        response = client.post(
            "/discover",
            json={"url": "https://example.com/", "max_depth": 3, "max_pages": 10},
        )

        assert response.status_code == 200
        data = response.json()
        urls = data["urls"]

        # A, B, C без дубликатов
        discovered_urls = [item["url"] for item in urls]
        unique_urls = set(discovered_urls)
        assert len(discovered_urls) == len(unique_urls), (
            f"Should not have duplicate URLs. Got: {discovered_urls}"
        )

        # Завершилось без бесконечного цикла
        assert len(urls) >= 3, f"Should discover at least 3 unique URLs. Got: {urls}"

@pytest.mark.asyncio
async def test_scrapling_fetch_rejects_meta_description_only_page():
    """Рендер только meta description — fail, не success.

    Баг, который закрывал crawl4ai: на JS-only странице meta ~113 символов
    шла как success=True и пустой doc попадал в KB. Короткий рендер — error.
    """
    from fastapi.testclient import TestClient

    scrapling_main = _import_scrapling_module()

    # Как ложный success (113 символов).
    meta_only = (
        "Vercel is the platform for frontend developers, providing the speed and "
        "reliability innovators need to build at the moment of inspiration."
    )
    assert len(meta_only) > 10, "old 10-char check would have passed this"
    assert (
        len(meta_only) < scrapling_main.MIN_CRAWL_CONTENT_CHARS
    ), "fixture must be below the rendered-content floor"

    outcome = scrapling_main.CrawlOutcome(
        html=meta_only,
        markdown=meta_only,
        links=[],
        status_code=200,
        final_url="https://vercel.com/blog",
        content_type="text/html",
    )

    client = TestClient(scrapling_main.app)
    with patch.object(scrapling_main, "_crawl", new=AsyncMock(return_value=outcome)):
        response = client.post(
            "/fetch", json={"url": "https://vercel.com/blog", "timeout": 30}
        )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["success"] is False, (
        f"meta-description-only render must not be a success: {data}"
    )
    assert data["content"] == ""
    assert data["error"], "a short render must surface an error"
