"""Нормализация и валидация URL."""

from __future__ import annotations

from urllib.parse import urlsplit

from app.integrations.crawler.url_safety import validate_url_safe


def normalize_url(url: str) -> str:
    """Нормализация URL для сравнения и UniqueConstraint."""
    url = url.strip().lower()
    if url.endswith("/"):
        url = url[:-1]
    if url.startswith("https://www."):
        url = url.replace("https://www.", "https://", 1)
    elif url.startswith("http://www."):
        url = url.replace("http://www.", "http://", 1)
    return url


def normalize_widget_origin(origin: str) -> str:
    raw_origin = origin.strip()
    if not raw_origin:
        raise ValueError("Widget origin cannot be empty")

    parsed = urlsplit(raw_origin)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Widget origins must start with http:// or https://")

    if parsed.username or parsed.password:
        raise ValueError("Widget origins cannot include credentials")

    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def validate_safe_ingest_url(url: str) -> str:
    """URL для ingest/webhook: длина + SSRF-гейты crawler."""
    normalized = (url or "").strip()
    if len(normalized) > 2048:
        raise ValueError("URL exceeds maximum length")
    safe, _reason = validate_url_safe(normalized)
    if not safe:
        raise ValueError(f"Invalid URL: {normalized}")
    return normalized
