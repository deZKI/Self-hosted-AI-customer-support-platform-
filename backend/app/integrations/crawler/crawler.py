"""全站抓取服务 - 使用 URLScraper"""

import logging

from app.core.logging import safe_error_message
from typing import List, Dict, Any, Optional, Callable
from dataclasses import dataclass

from .scraper import URLScraper
from app.modules.knowledge.models import normalize_url

logger = logging.getLogger(__name__)


@dataclass
class CrawlPageResult:
    """单个页面爬取结果"""
    url: str
    title: str
    content: str
    content_hash: str
    depth: int
    success: bool
    error: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


class SiteCrawler:
    """全站爬取器 - 使用 URLScraper 发现并抓取页面"""

    def __init__(
        self,
        timeout: int = 60,
        user_agent: str = "",
    ):
        self.scraper = URLScraper(
            timeout=timeout,
        )

    def _build_page_result(
        self,
        url: str,
        fetch_result: Dict[str, Any],
        depth: int,
    ) -> CrawlPageResult:
        metadata = dict(fetch_result.get("metadata") or {})
        metadata["depth"] = depth

        final_url = metadata.get("final_url") or url
        success = bool(fetch_result.get("success"))

        return CrawlPageResult(
            url=final_url,
            title=fetch_result.get("title") or "",
            content=fetch_result.get("content") or "",
            content_hash=fetch_result.get("content_hash") or "",
            depth=depth,
            success=success,
            error=fetch_result.get("error"),
            metadata=metadata,
        )

    async def crawl_site(
        self,
        url: str,
        max_depth: int = 2,
        max_pages: int = 500,
        include_external: bool = False,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> List[CrawlPageResult]:
        """
        全站爬取，返回所有页面内容

        Args:
            url: 起始URL
            max_depth: 最大爬取深度
            max_pages: 最大页面数量（包含起始URL）
            include_external: 是否包含外部链接（当前未启用）
            should_cancel: Optional callback to check if crawl should be cancelled.
                Returns True if the crawl should stop immediately.

        Returns:
            爬取结果列表
        """
        logger.info(
            "[SiteCrawler] вызов crawl_site: url=%s, depth=%s, pages=%s",
            url,
            max_depth,
            max_pages,
            extra={"event": "crawler.site_crawl.started"},
        )

        if include_external:
            logger.info("[SiteCrawler] include_external игнорируется crawler на базе URLScraper")

        # Check cancellation before starting
        if should_cancel and should_cancel():
            logger.info("[SiteCrawler] Обход отменён до старта")
            return []

        candidate_urls: List[tuple[str, int]] = [(url, 0)]

        if max_depth > 0 and max_pages > 1:
            try:
                # Check cancellation before discovery
                if should_cancel and should_cancel():
                    logger.info("[SiteCrawler] Обход отменён до discovery")
                    return []

                discovered_urls = await self.scraper.discover_subpages(
                    url,
                    max_depth=max_depth,
                    max_pages=max_pages,
                )
                # Use normalized URLs for deduplication to prevent fetching
                # the same page twice under different URL variants (e.g., www vs non-www)
                existing_urls = {normalize_url(candidate_url) for candidate_url, _ in candidate_urls}
                for discovered_url, discovered_depth in discovered_urls:
                    norm = normalize_url(discovered_url)
                    if norm not in existing_urls:
                        candidate_urls.append((discovered_url, discovered_depth))
                        existing_urls.add(norm)
                    if len(candidate_urls) >= max_pages:
                        break
            except Exception as e:
                logger.warning("[SiteCrawler] Не удалось обнаружить подстраницы для %s: %s", url, safe_error_message(e))

        results: List[CrawlPageResult] = []

        for page_url, page_depth in candidate_urls[:max_pages]:
            # Check cancellation before each page fetch
            if should_cancel and should_cancel():
                logger.info("[SiteCrawler] Обход отменён после %s страниц", len(results))
                break

            fetch_result = await self.scraper.fetch(page_url)
            page_result = self._build_page_result(page_url, fetch_result, page_depth)
            results.append(page_result)

            if page_result.success:
                logger.debug(
                    "[SiteCrawler] Страница обработана: %s, content_length=%s",
                    page_result.url,
                    len(page_result.content),
                )
            else:
                logger.warning(
                    "[SiteCrawler] Не удалось обработать страницу %s: %s",
                    page_url,
                    page_result.error,
                )

        logger.info(
            "[SiteCrawler] Обход завершён: %s страниц с %s",
            len(results),
            url,
            extra={"event": "crawler.site_crawl.completed", "results_count": len(results)},
        )
        return results

    async def crawl_single_page(self, url: str) -> CrawlPageResult:
        """
        爬取单个页面

        Args:
            url: 要爬取的URL

        Returns:
            页面爬取结果
        """
        fetch_result = await self.scraper.fetch(url)
        return self._build_page_result(url, fetch_result, depth=0)
