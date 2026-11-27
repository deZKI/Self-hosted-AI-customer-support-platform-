"""HTTP-клиент сервиса Scrapling"""

import httpx
import logging

from app.core.logging import safe_error_message
from typing import Dict, Any, List, Tuple
from datetime import datetime, timezone

from app.core.config import settings

logger = logging.getLogger(__name__)


class ScraplingClient:
    """HTTP-клиент микросервиса Scrapling"""

    def __init__(self, base_url: str = None, timeout: int = 60):
        self.base_url = (base_url or settings.scrapling_service_url).rstrip("/")
        self.timeout = timeout

    async def fetch(self, url: str) -> Dict[str, Any]:
        """Fetch и извлечение одного URL через Scrapling.

        Args:
            url: URL для fetch

        Returns:
            словарь с title, content, content_hash, metadata, success
        """
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(
                    f"{self.base_url}/fetch",
                    json={"url": url, "timeout": self.timeout},
                )
                resp.raise_for_status()
                data = resp.json()

                # Серверная метка времени в metadata
                if data.get("success") and data.get("metadata"):
                    data["metadata"]["fetched_at"] = datetime.now(timezone.utc).isoformat()
                    data["metadata"]["fetcher"] = "scrapling"

                return data

        except httpx.TimeoutException:
            logger.error("Таймаут загрузки %s через Scrapling (%s с)", url, self.timeout)
            return {"success": False, "error": f"Timeout after {self.timeout} seconds"}
        except httpx.ConnectError:
            logger.error("Не удалось подключиться к Scrapling по адресу %s", self.base_url)
            return {"success": False, "error": "Scrapling service unavailable"}
        except Exception as e:
            logger.error("Ошибка Scrapling-клиента для %s: %s", url, safe_error_message(e))
            return {"success": False, "error": str(e)}

    async def discover_subpages(
        self, url: str, max_depth: int = 1, max_pages: int = 20
    ) -> List[Tuple[str, int]]:
        """Найти ссылки на дочерние страницы через Scrapling.

        Args:
            url: стартовый URL
            max_depth: макс. глубина crawl
            max_pages: макс. число страниц

        Returns:
            список [(url, depth), ...]
        """
        # Таймаут: BFS в scrapling — ~30s на страницу; не обрывать max(self.timeout, 30 + max_pages * 30).
        discover_timeout = max(self.timeout, 30 + max_pages * 30)
        try:
            async with httpx.AsyncClient(timeout=discover_timeout) as client:
                resp = await client.post(
                    f"{self.base_url}/discover",
                    json={
                        "url": url,
                        "max_depth": max_depth,
                        "max_pages": max_pages,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                return [(item["url"], item["depth"]) for item in data.get("urls", [])]

        except httpx.TimeoutException:
            logger.error("Таймаут discovery подстраниц с %s через Scrapling", url)
            return []
        except httpx.ConnectError:
            logger.error("Не удалось подключиться к Scrapling по адресу %s", self.base_url)
            return []
        except Exception as e:
            logger.error("Ошибка Scrapling-клиента при discovery с %s: %s", url, safe_error_message(e))
            return []

    async def health_check(self) -> bool:
        """Доступен ли сервис Scrapling"""
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{self.base_url}/health")
                return resp.status_code == 200
        except Exception:
            return False


# Глобальный экземпляр по умолчанию
_default_client: ScraplingClient = None


def get_scrapling_client() -> ScraplingClient:
    """Глобальный экземпляр ScraplingClient"""
    global _default_client
    if _default_client is None:
        _default_client = ScraplingClient()
    return _default_client
