"""
Сервис загрузки веб-страниц.

Страницы рендерит общий in-process headless Chromium (crawl4ai), поэтому
JS-only сайты отдают реальный контент, а не meta description.
Лёгкий fallback curl_cffi / httpx + readability-lxml остаётся для хостов,
где браузер не стартует.
"""

import asyncio
import hashlib
import inspect
import ipaddress
import logging
import os
import re
import socket
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import List, NamedTuple, Optional
from urllib.parse import urljoin, urlparse, urlsplit

from bs4 import BeautifulSoup
from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig
import httpx
from curl_cffi import requests as curl_requests
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from readability import Document

# Отдельный сервис: простой stdout-текст (как backend LOG_FORMAT=text).
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    force=True,
)
logger = logging.getLogger(__name__)

# crawl4ai рендерит страницу: без JS остаётся только meta description
# (113–196 символов в замерах), а старый порог 10 символов считал это успехом
# и сохранял пустой документ. У нормальной страницы markdown — тысячи символов,
# всё ниже порога = сбой рендера, а не «короткая страница».
MIN_CRAWL_CONTENT_CHARS = 200


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    yield
    await _close_crawler()


app = FastAPI(title="Scrapling Service", version="2.0.0", lifespan=_lifespan)

# Заголовки под TLS-impersonation браузера
DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
}


def _is_unsafe_ip(host: str) -> bool:
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if addr in ipaddress.ip_network("198.18.0.0/15"):
        return False
    return (
        addr.is_loopback
        or addr.is_private
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
    )


# SSRF_PROTECTION_ENABLED зеркалит флаг бэкенда. По умолчанию выкл.: за
# fake-ip / ULA proxy любой публичный сайт резолвится в private range,
# и проверка resolved-IP резала бы все fetch. Scheme, credentials, localhost
# и IP-literal всегда проверяем (без DNS, ложных срабатываний нет); DNS-range
# — только под флагом. Та же схема, что backend/services/url_safety.py.
_SSRF_ENABLED = os.getenv("SSRF_PROTECTION_ENABLED", "").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}


def _validate_fetch_url_safe(url: str):
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("Unsafe redirect target scheme")
    if parsed.username or parsed.password:
        raise ValueError("Unsafe redirect target credentials")
    hostname = parsed.hostname
    if not hostname or hostname.lower() == "localhost":
        raise ValueError("Unsafe redirect target host")
    try:
        ipaddress.ip_address(hostname)
        raise ValueError("Unsafe redirect target IP literal")
    except ValueError as e:
        if "Unsafe" in str(e):
            raise
    if not _SSRF_ENABLED:
        return
    for info in socket.getaddrinfo(hostname, None):
        if _is_unsafe_ip(info[4][0]):
            raise ValueError("Unsafe redirect target resolved IP")


def _curl_get(url: str, timeout: int):
    return curl_requests.get(
        url,
        headers=DEFAULT_HEADERS,
        timeout=timeout,
        impersonate="chrome120",
        allow_redirects=False,
    )


def _httpx_get(url: str, timeout: int):
    return httpx.get(
        url, headers=DEFAULT_HEADERS, timeout=timeout, follow_redirects=False
    )


def _fetch_following_safe_redirects(url: str, timeout: int, getter):
    current_url = url
    for _ in range(6):
        _validate_fetch_url_safe(current_url)
        resp = getter(current_url, timeout)
        status_code = resp.status_code
        if status_code not in {301, 302, 303, 307, 308}:
            return (
                resp.text,
                status_code,
                str(resp.url),
                resp.headers.get("content-type", ""),
            )
        location = resp.headers.get("location")
        if not location:
            return (
                resp.text,
                status_code,
                str(resp.url),
                resp.headers.get("content-type", ""),
            )
        current_url = urljoin(str(resp.url), location)
    raise ValueError("Too many redirects")


class FetchResult(tuple):
    """`(html, status_code, final_url, content_type)` плюс extras crawl4ai.

    Обычный tuple сохраняет контракт BFS `/discover` (и тесты, что патчат
    `_fetch_with_fallback` 4-tuple), а `/fetch` может предпочесть markdown,
    который crawl4ai уже отдал.
    """

    def __new__(
        cls, html, status_code, final_url, content_type, markdown=None, fetcher="crawl4ai"
    ):
        self = super().__new__(cls, (html, status_code, final_url, content_type))
        self.markdown = markdown
        self.fetcher = fetcher
        return self


class CrawlOutcome(NamedTuple):
    html: str
    markdown: Optional[str]
    links: List[str]
    status_code: int
    final_url: str
    content_type: str


# Один браузер на процесс: `arun` concurrent-safe, а Chromium на каждый
# запрос — секунды и сотни МБ.
_crawler = None
_crawler_lock = asyncio.Lock()


async def _get_crawler():
    global _crawler
    if _crawler is not None:
        return _crawler
    async with _crawler_lock:
        if _crawler is None:
            crawler = AsyncWebCrawler(config=BrowserConfig(headless=True, verbose=False))
            await crawler.start()
            _crawler = crawler
    return _crawler


async def _close_crawler() -> None:
    global _crawler
    if _crawler is None:
        return
    crawler, _crawler = _crawler, None
    try:
        await crawler.close()
    except Exception as e:
        logger.warning("Закрытие crawl4ai не удалось: %s", e)


async def _crawl(url: str, timeout: int) -> CrawlOutcome:
    """Рендер `url` через crawl4ai. Любой сбой — исключение, caller уйдёт в fallback."""
    _validate_fetch_url_safe(url)
    crawler = await _get_crawler()
    run_config = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        page_timeout=int(timeout * 1000),
    )
    # page_timeout ограничивает одну навигацию; внешний wait_for ещё ловит
    # «браузер молчит» и первый запуск Chromium.
    result = await asyncio.wait_for(
        crawler.arun(url=url, config=run_config), timeout=timeout + 10
    )
    if not result.success and not result.html:
        raise RuntimeError(result.error_message or "crawl4ai returned no page")

    markdown = None
    md = result.markdown
    if md is not None:
        markdown = (
            (getattr(md, "fit_markdown", None) or "").strip()
            or (getattr(md, "raw_markdown", None) or "").strip()
            or None
        )

    headers = result.response_headers or {}
    content_type = (
        headers.get("content-type")
        or headers.get("Content-Type")
        or "text/html"
    )
    internal = (result.links or {}).get("internal") or []
    return CrawlOutcome(
        html=result.html or "",
        markdown=markdown,
        links=[link["href"] for link in internal if link.get("href")],
        status_code=int(result.status_code or 0),
        final_url=result.redirected_url or result.url or url,
        content_type=content_type,
    )


async def _fetch_with_fallback(url: str, timeout: int = 30) -> FetchResult:
    try:
        outcome = await _crawl(url, timeout)
        return FetchResult(
            outcome.html,
            outcome.status_code,
            outcome.final_url,
            outcome.content_type,
            markdown=outcome.markdown,
            fetcher="crawl4ai",
        )
    except Exception as e:
        # Нет Chromium / OOM / timeout: лёгкий путь всё равно должен работать.
        logger.warning("crawl4ai не удался для %s: %s, переход на curl_cffi/httpx", url, e)
    try:
        html, status_code, final_url, content_type = _fetch_following_safe_redirects(
            url, timeout, _curl_get
        )
    except Exception as e:
        logger.warning("curl_cffi не удался для %s: %s, переход на httpx", url, e)
        html, status_code, final_url, content_type = _fetch_following_safe_redirects(
            url, timeout, _httpx_get
        )
    return FetchResult(
        html, status_code, final_url, content_type, fetcher="scrapling"
    )


class FetchRequest(BaseModel):
    url: str = Field(..., max_length=2048)
    timeout: int = Field(60, ge=1, le=60)


class FetchResponse(BaseModel):
    title: str
    content: str
    content_hash: str
    metadata: dict
    success: bool
    error: Optional[str] = None


class DiscoverRequest(BaseModel):
    url: str = Field(..., max_length=2048)
    max_depth: int = Field(1, ge=1, le=5)
    max_pages: int = Field(20, ge=1, le=500)


class DiscoverResponse(BaseModel):
    urls: List[dict]


@app.get("/health")
async def health():
    return {"status": "healthy"}


def _resolve_title(title: str, html: str, url: str) -> str:
    """Fallback-заголовок, если основной экстрактор вернул пусто."""
    if title and title != "[no-title]":
        return title
    soup = BeautifulSoup(html, "lxml")
    if soup.h1:
        return soup.h1.get_text().strip()
    text = soup.get_text()
    m = re.search(r"^\s*#\s+(.+)", text, re.MULTILINE)
    if m:
        return m.group(1).strip()
    path = urlparse(url).path.rstrip("/")
    if path:
        return path.split("/")[-1]
    return ""


# Ключевые слова неконтентных зон (nav, footer, sidebar, ads)
NEGATIVE_KEYWORDS = [
    'footer', 'sidebar', 'nav', 'navigation', 'menu', 'header',
    'advertisement', 'ad-', 'ads-', 'social', 'share', 'comment',
    'related', 'recommend', 'breadcrumb', 'pagination', 'pager',
    'copyright', 'legal', 'disclaimer', 'cookie', 'gdpr',
]

# Ключевые слова зон основного контента
POSITIVE_KEYWORDS = [
    'article', 'content', 'post', 'entry', 'text', 'body',
    'main', 'story', 'blog', 'product', 'description', 'detail',
]


def _clean_template_content(content: str, min_unique_ratio: float = 0.3) -> str:
    """Убрать повторяющийся шаблонный контент между страницами.

    На части сайтов футер/контакты дублируются на каждой странице.
    Функция находит и удаляет такие шаблонные блоки.

    Args:
        content: извлечённый текст
        min_unique_ratio: минимальная доля уникальных строк (по умолчанию 0.3)

    Returns:
        очищенный текст без шаблонных секций
    """
    if not content or len(content) < 100:
        return content

    lines = content.split('\n')
    if len(lines) < 3:
        return content

    line_counts = {}
    for line in lines:
        stripped = line.strip()
        if len(stripped) < 10:  # короткие строки пропускаем
            continue
        line_counts[stripped] = line_counts.get(stripped, 0) + 1

    template_lines = set()
    for line, count in line_counts.items():
        if count >= 2 and len(line) > 20:  # повторяющиеся длинные строки
            template_lines.add(line)

    # Если >50% значимых строк — шаблон, фильтруем.
    if len(template_lines) > 0:
        total_significant = sum(1 for l in lines if len(l.strip()) > 20)
        template_ratio = len(template_lines) / max(total_significant, 1)

        if template_ratio > 0.5:  # высокая доля шаблонного текста
            cleaned_lines = []
            for line in lines:
                stripped = line.strip()
                if stripped not in template_lines:
                    cleaned_lines.append(line)

            cleaned_content = '\n'.join(cleaned_lines)
            if len(cleaned_content.strip()) >= 50:  # остаётся достаточно контента
                return cleaned_content

    return content


def _extract_content(html: str, url: str) -> tuple:
    """Достать title и основной контент из HTML через readability-lxml."""
    try:
        doc = Document(
            html,
            url=url,  # для разрешения относительных URL
            min_text_length=50,  # отсечь короткие блоки (дефолт 25)
            retry_length=300,    # более агрессивный порог повтора (дефолт 250)
            positive_keywords=POSITIVE_KEYWORDS,
            negative_keywords=NEGATIVE_KEYWORDS,
        )
        title = doc.title() or ""
        content_html = doc.summary()
        soup = BeautifulSoup(content_html, "lxml")
        content = soup.get_text(separator="\n", strip=True)

        content = _clean_template_content(content)

        title = _resolve_title(title, html, url)
        return title, content
    except Exception:
        soup = BeautifulSoup(html, "lxml")
        title = ""
        if soup.title and soup.title.string:
            title = soup.title.string.strip()
        elif soup.h1:
            title = soup.h1.get_text().strip()

        for tag in soup(
            ["script", "style", "nav", "header", "footer", "aside", "iframe",
             "noscript", "form", "button", "input", "select", "textarea"]
        ):
            tag.decompose()

        for class_pattern in ['nav', 'menu', 'sidebar', 'footer', 'header', 'ad', 'social', 'share', 'comment', 'related']:
            for tag in soup.find_all(class_=lambda c: c and class_pattern in str(c).lower()):
                tag.decompose()

        main = (
            soup.find("main")
            or soup.find("article")
            or soup.find("div", class_=lambda c: c and 'content' in str(c).lower())
            or soup.find("div", id=lambda i: i and 'content' in str(i).lower())
            or soup.find("div", class_=lambda c: c and 'main' in str(c).lower())
            or soup.find("body")
        )
        content = (
            main.get_text(separator="\n", strip=True)
            if main
            else soup.get_text(separator="\n", strip=True)
        )

        content = _clean_template_content(content)

        title = _resolve_title(title, html, url)
        return title, content


@app.post("/fetch", response_model=FetchResponse)
async def fetch_url(request: FetchRequest):
    try:
        logger.info("Загрузка URL: %s", request.url, extra={"event": "scrapling.fetch.started"})

        fetched = await _fetch_with_fallback(request.url, request.timeout)
        html, status_code, final_url, content_type = fetched
        markdown = getattr(fetched, "markdown", None)
        fetcher = getattr(fetched, "fetcher", "crawl4ai")
        min_chars = MIN_CRAWL_CONTENT_CHARS if fetcher == "crawl4ai" else 10

        if status_code >= 400:
            return FetchResponse(
                title="",
                content="",
                content_hash="",
                metadata={
                    "url": request.url,
                    "status_code": status_code,
                    "fetcher": fetcher,
                },
                success=False,
                error=f"HTTP {status_code}",
            )

        if (
            "text/html" not in content_type.lower()
            and "text/plain" not in content_type.lower()
        ):
            return FetchResponse(
                title="",
                content="",
                content_hash="",
                metadata={
                    "url": request.url,
                    "content_type": content_type,
                    "fetcher": fetcher,
                },
                success=False,
                error=f"Unsupported content type: {content_type}",
            )

        # Markdown crawl4ai уже без chrome-обвязки — readability и
        # `_clean_template_content` пропускаем; readability по HTML — fallback,
        # если markdown нет или он слишком короткий, чтобы доверять.
        if markdown and len(markdown.strip()) >= min_chars:
            title = _resolve_title("", html, request.url)
            content_text = markdown
        else:
            title, content_text = _extract_content(html, request.url)

        if not content_text or len(content_text.strip()) < min_chars:
            return FetchResponse(
                title=title or "",
                content="",
                content_hash="",
                metadata={"url": request.url, "fetcher": fetcher},
                success=False,
                error=(
                    "Rendered page produced no readable content "
                    "(JavaScript did not run or the page is a shell)"
                    if fetcher == "crawl4ai"
                    else "Extracted content is too short or empty"
                ),
            )

        content_hash = hashlib.sha256(content_text.encode("utf-8")).hexdigest()

        metadata = {
            "url": request.url,
            "final_url": final_url or request.url,
            "status_code": status_code,
            "content_type": content_type,
            "content_length": len(html),
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "fetcher": fetcher,
        }

        logger.info(
            "Успешно загружено %s: %s символов",
            request.url,
            len(content_text),
            extra={"event": "scrapling.fetch.completed"},
        )
        return FetchResponse(
            title=title or "",
            content=content_text,
            content_hash=content_hash,
            metadata=metadata,
            success=True,
        )

    except Exception as e:
        logger.error("Ошибка загрузки %s: %s", request.url, e, extra={"event": "scrapling.fetch.failed"})
        error_str = str(e)

        # Человекочитаемые сообщения для типичных SSL/TLS и сетевых сбоев.
        friendly_error = error_str
        if "SSL" in error_str or "TLS" in error_str or "UNEXPECTED_EOF" in error_str:
            friendly_error = "SSL/TLS connection error: The website has a security certificate problem or an unstable connection. Please try again later or use a different URL."
        elif "timeout" in error_str.lower() or "timed out" in error_str.lower():
            friendly_error = "Connection timeout: The website took too long to respond. Please try again later."
        elif "connection refused" in error_str.lower() or "connect error" in error_str.lower():
            friendly_error = "Connection refused: The website is not accessible or blocking requests."
        elif "403" in error_str or "Forbidden" in error_str:
            friendly_error = "Access denied (HTTP 403): The website is blocking automated access."
        elif "404" in error_str or "Not Found" in error_str:
            friendly_error = "Page not found (HTTP 404): The URL does not exist."
        elif "chunked" in error_str.lower():
            friendly_error = "Data transfer error: The website's response was incomplete or corrupted. This may be a temporary issue."

        return FetchResponse(
            title="",
            content="",
            content_hash="",
            metadata={"url": request.url, "fetcher": "crawl4ai", "raw_error": error_str},
            success=False,
            error=friendly_error,
        )


def _extract_links_from_html(
    html: str, base_url: str, base_domain: str, base_path: str
) -> List[str]:
    """Достать валидные ссылки из HTML в пределах base domain и path."""
    base_path_with_slash = "/" if base_path == "/" else f"{base_path}/"
    soup = BeautifulSoup(html, "lxml")
    links = []

    for link in soup.find_all("a", href=True):
        href = link["href"]
        if href.startswith("#") or href.startswith("javascript:"):
            continue
        if href.startswith("mailto:") or href.startswith("tel:"):
            continue

        full_url = urljoin(base_url, href)
        parsed = urlparse(full_url)

        if parsed.netloc != base_domain:
            continue

        normalized_path = parsed.path or "/"
        normalized = f"{parsed.scheme}://{parsed.netloc}{normalized_path}"
        if (
            normalized.endswith("/")
            and normalized != f"{parsed.scheme}://{parsed.netloc}/"
        ):
            normalized = normalized[:-1]
            normalized_path = normalized_path[:-1]

        is_subpath = normalized_path == base_path or normalized_path.startswith(
            base_path_with_slash
        )
        if not is_subpath:
            continue

        links.append(normalized)

    return links


@app.post("/discover", response_model=DiscoverResponse)
async def discover_links(request: DiscoverRequest):
    try:
        logger.info(
            "Discovery ссылок с %s: max_depth=%s, max_pages=%s",
            request.url,
            request.max_depth,
            request.max_pages,
            extra={"event": "scrapling.discover.started"},
        )

        parsed_base = urlparse(request.url)
        base_domain = parsed_base.netloc
        base_path = parsed_base.path or "/"
        if base_path != "/" and base_path.endswith("/"):
            base_path = base_path[:-1]

        seed_url = f"{parsed_base.scheme}://{parsed_base.netloc}{base_path}"
        if (
            seed_url.endswith("/")
            and seed_url != f"{parsed_base.scheme}://{parsed_base.netloc}/"
        ):
            seed_url = seed_url[:-1]

        # BFS-очередь: (url, depth)
        from collections import deque

        queue = deque([(seed_url, 0)])
        seen_urls = {seed_url}
        discovered = [{"url": seed_url, "depth": 0}]

        logger.info("Старт BFS-обхода с seed: %s", seed_url)

        while queue and len(discovered) < request.max_pages:
            current_url, current_depth = queue.popleft()

            if current_depth >= request.max_depth:
                continue

            logger.debug("Загрузка %s на глубине %s", current_url, current_depth)

            try:
                # Терпим sync-callable: BFS-тесты подменяют
                # `_fetch_with_fallback` обычной 4-tuple функцией.
                fetched = _fetch_with_fallback(current_url, 30)
                if inspect.isawaitable(fetched):
                    fetched = await fetched
                html, status_code, _, _ = fetched

                if status_code >= 400:
                    logger.warning("HTTP %s для %s", status_code, current_url)
                    continue

                links = _extract_links_from_html(
                    html, current_url, base_domain, base_path
                )

                for link in links:
                    if link in seen_urls:
                        continue

                    seen_urls.add(link)
                    next_depth = current_depth + 1
                    discovered.append({"url": link, "depth": next_depth})

                    if (
                        next_depth < request.max_depth
                        and len(discovered) < request.max_pages
                    ):
                        queue.append((link, next_depth))

                    if len(discovered) >= request.max_pages:
                        break

            except Exception as e:
                logger.warning("Ошибка загрузки %s: %s", current_url, e)
                continue

        logger.info(
            "Обнаружено %s ссылок с %s",
            len(discovered),
            request.url,
            extra={"event": "scrapling.discover.completed", "results_count": len(discovered)},
        )
        return DiscoverResponse(urls=discovered[: request.max_pages])

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Ошибка discovery ссылок с %s: %s", request.url, e, extra={"event": "scrapling.discover.failed"})
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8001)
