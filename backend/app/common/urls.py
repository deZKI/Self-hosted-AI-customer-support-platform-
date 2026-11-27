"""Нормализация URL (дедупликация источников)."""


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
