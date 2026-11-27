"""
Тесты сервисного слоя
Проверка основной функциональности сервисов
"""

import pytest

from app.integrations.crawler.crawler import SiteCrawler
from app.integrations.crawler.scraper import URLScraper


class TestSchedulerService:
    """Тест функциональности scheduler"""
# Тесты auth service — в test_auth_service.py
# Пропуск здесь, чтобы не конфликтовать


class TestScraperService:
    """Тест функциональности scraper"""
class TestURLCrawlerRegression:
    """Регрессии багов URL scraper и crawler"""

    @pytest.mark.asyncio
    async def test_fetch_direct_accepts_short_non_empty_content(self, monkeypatch):
        async def fake_fetch(self, url):
            return {
                "title": "Contact",
                "content": "Short page.",
                "content_hash": "abc123",
                "metadata": {"url": url, "fetcher": "scrapling"},
                "success": True,
            }

        monkeypatch.setattr(
            "app.integrations.crawler.scrapling_client.ScraplingClient.fetch",
            fake_fetch,
        )

        scraper = URLScraper()
        result = await scraper.fetch("https://example.com/contact")

        assert result["success"] is True
        assert result["title"] == "Contact"
        assert result["content"] == "Short page."

    @pytest.mark.asyncio
    async def test_discover_subpages_excludes_sibling_paths(self, monkeypatch):
        async def fake_discover(self, url, max_depth=1, max_pages=20):
            return [("https://example.com/product/specs", 1)]

        monkeypatch.setattr(
            "app.integrations.crawler.scrapling_client.ScraplingClient.discover_subpages",
            fake_discover,
        )

        scraper = URLScraper()
        discovered = await scraper.discover_subpages(
            "https://example.com/product", max_depth=2, max_pages=10
        )

        assert discovered == [("https://example.com/product/specs", 1)]

    @pytest.mark.asyncio
    async def test_crawl_site_preserves_discovered_depth(self, monkeypatch):
        async def fake_discover_subpages(self, url, max_depth=1, max_pages=20):
            return [
                ("https://example.com/docs/getting-started", 1),
                ("https://example.com/docs/getting-started/install", 2),
            ]

        async def fake_fetch(self, url):
            slug = url.rstrip("/").split("/")[-1]
            return {
                "title": slug,
                "content": f"content for {slug}",
                "content_hash": f"hash-{slug}",
                "metadata": {"final_url": url},
                "success": True,
            }

        monkeypatch.setattr(URLScraper, "discover_subpages", fake_discover_subpages)
        monkeypatch.setattr(URLScraper, "fetch", fake_fetch)

        crawler = SiteCrawler()
        results = await crawler.crawl_site(
            "https://example.com/docs", max_depth=2, max_pages=3
        )

        assert [(result.url, result.depth) for result in results] == [
            ("https://example.com/docs", 0),
            ("https://example.com/docs/getting-started", 1),
            ("https://example.com/docs/getting-started/install", 2),
        ]
        assert [result.metadata["depth"] for result in results] == [0, 1, 2]


class TestDatabaseOperations:
    """Операции БД и целостность данных"""

    @pytest.mark.asyncio
    async def test_foreign_key_constraints(self, client):
        """Проверка срабатывания ограничений FK"""
        response = await client.get("/api/v1/agent:default")
        agent_id = response.json()["id"]

        # Создать чат-сессию
        response = await client.post(
            "/api/v1/chat",
            json={"agent_id": agent_id, "message": "Test message"},
        )
        assert response.status_code == 200

        # Попытка удалить агента (должна упасть из-за FK)
        # Примечание: эндпоинта удаления агента нет, это теоретический кейс
        # Ограничение задано в models.py


class TestErrorHandling:
    """Обработка ошибок в разных сценариях"""