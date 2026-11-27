"""Fetch URL и извлечение контента через микросервис Scrapling"""

import hashlib
from typing import Dict, Any, List, Tuple
import logging

from app.core.logging import safe_error_message

from app.integrations.crawler.url_safety import validate_url_safe
from app.integrations.crawler.scrapling_client import get_scrapling_client
from app.integrations.crawler.scraping_provider import fetch_with_provider, discover_with_provider

logger = logging.getLogger(__name__)


class URLScraper:
    """URL-скрапер через микросервис Scrapling"""

    def __init__(self, timeout: int = 60):
        self.timeout = timeout
        self._scrapling_client = None

    def _get_client(self):
        """Ленивое получение клиента Scrapling"""
        if self._scrapling_client is None:
            self._scrapling_client = get_scrapling_client()
        return self._scrapling_client

    async def fetch(
        self,
        url: str,
        agent_id: str | None = None,
        workspace_id: int | None = None,
    ) -> Dict[str, Any]:
        """Скачать URL и извлечь основной контент.

        Args:
            url: URL для fetch

        Returns:
            словарь с title, content, content_hash, metadata
        """
        # Проверка SSRF
        safe, reason = validate_url_safe(url)
        if not safe:
            logger.warning("Заблокирована небезопасная загрузка %s: %s", url, reason)
            return {
                "success": False,
                "error": f"Unsafe URL: {reason}",
                "title": None,
                "content": None,
                "content_hash": None,
                "metadata": None,
            }

        try:
            if agent_id and workspace_id is not None:
                result = await fetch_with_provider(
                    url=url,
                    agent_id=agent_id,
                    workspace_id=workspace_id,
                )
            else:
                client = self._get_client()
                result = await client.fetch(url)

            if result.get("success"):
                logger.debug(
                    "Успешно загружено %s через Scrapling: %s символов",
                    url,
                    len(result.get("content", "")),
                )
            else:
                logger.warning(
                    "Загрузка Scrapling не удалась для %s: %s",
                    url,
                    result.get("error"),
                )

            return result

        except Exception as e:
            logger.error("Ошибка загрузки %s: %s", url, safe_error_message(e))
            return {
                "success": False,
                "error": str(e),
                "title": None,
                "content": None,
                "content_hash": None,
                "metadata": None,
            }

    async def discover_subpages(
        self,
        url: str,
        max_depth: int = 1,
        max_pages: int = 20,
        agent_id: str | None = None,
        workspace_id: int | None = None,
    ) -> List[Tuple[str, int]]:
        """Найти дочерние страницы URL.

        Args:
            url: стартовый URL
            max_depth: макс. глубина crawl
            max_pages: макс. число страниц

        Returns:
            список найденных (url, depth)
        """
        # Проверка SSRF
        safe, reason = validate_url_safe(url)
        if not safe:
            logger.warning("Заблокирован небезопасный seed URL %s: %s", url, reason)
            return []

        try:
            if agent_id and workspace_id is not None:
                discovered = await discover_with_provider(
                    url=url,
                    agent_id=agent_id,
                    workspace_id=workspace_id,
                    max_depth=max_depth,
                    max_pages=max_pages,
                )
            else:
                client = self._get_client()
                discovered = await client.discover_subpages(
                    url, max_depth=max_depth, max_pages=max_pages
                )
            logger.info(
                "Обнаружено %s подстраниц с %s",
                len(discovered),
                url,
                extra={"event": "crawler.discover.completed", "results_count": len(discovered)},
            )
            return discovered

        except Exception as e:
            logger.error("Ошибка discovery подстраниц с %s: %s", url, safe_error_message(e))
            return []


class URLNormalizer:
    """Нормализация URL"""

    @staticmethod
    def normalize(url: str) -> str:
        """Нормализовать URL (для дедупликации).

        Args:
            url: исходный URL

        Returns:
            нормализованный URL
        """
        url = url.strip().lower()

        if url.endswith("/"):
            url = url[:-1]

        if url.startswith("https://www."):
            url = url.replace("https://www.", "https://", 1)
        elif url.startswith("http://www."):
            url = url.replace("http://www.", "http://", 1)

        from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

        parsed = urlparse(url)
        query_params = parse_qsl(parsed.query, keep_blank_values=True)

        tracking_params = {
            "utm_source",
            "utm_medium",
            "utm_campaign",
            "utm_term",
            "utm_content",
            "fbclid",
            "gclid",
            "msclkid",
            "_ga",
            "_gid",
        }

        filtered_params = [(k, v) for k, v in query_params if k not in tracking_params]

        if filtered_params:
            query_string = urlencode(filtered_params, doseq=True)
            new_parsed = parsed._replace(query=query_string)
        else:
            new_parsed = parsed._replace(query="")

        return urlunparse(new_parsed)


def check_content_changed(old_hash: str, new_content: str) -> bool:
    """Изменилось ли содержимое"""
    new_hash = hashlib.sha256(new_content.encode("utf-8")).hexdigest()
    return old_hash != new_hash
