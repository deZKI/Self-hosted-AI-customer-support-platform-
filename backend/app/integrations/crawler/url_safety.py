"""Валидация безопасности URL.

SSRF protection is OFF by default: an installation behind a proxy resolver
(sing-box / clash fake-ip, corporate split-horizon DNS) hands out addresses in
private and ULA ranges for ordinary public sites, so the resolved-IP check
rejects every real fetch. Enable it with `SSRF_PROTECTION_ENABLED=true` when
the deployment is reachable by untrusted users and its own network is worth
protecting (cloud metadata, internal admin surfaces).

Scheme, credential and empty-host checks always run — they are input hygiene,
not SSRF: they cost no DNS lookup and keep `file://` out of the fetcher.
"""

from functools import lru_cache
import ipaddress
import logging
import socket
from urllib.parse import urlsplit

from app.core.config import settings

logger = logging.getLogger(__name__)

_ALLOWED_SCHEMES = frozenset({"http", "https"})


def _is_unsafe_ip(host: str) -> bool:
    """Проверить, попадает ли IP (resolved или literal) в небезопасные диапазоны."""
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False

    # 198.18.0.0/15 — IANA benchmarking (RFC 2544); у хостеров бывают публичные сайты;
    # ipaddress ошибочно считает диапазон is_private.
    if addr in ipaddress.ip_network("198.18.0.0/15"):
        return False

    if addr.is_loopback or addr.is_private:
        return True
    if addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return True
    return False


@lru_cache(maxsize=512)
def _resolve_and_check(hostname: str) -> tuple[bool, str]:
    """Резолв hostname и проверка всех IP на безопасность."""
    try:
        infos = socket.getaddrinfo(hostname, None)
    except OSError as e:
        return False, f"DNS resolution failed: {e}"

    seen_ips = set()
    for family, _, _, _, sockaddr in infos:
        ip_str = sockaddr[0]
        if ip_str in seen_ips:
            continue
        seen_ips.add(ip_str)
        if _is_unsafe_ip(ip_str):
            return False, f"Resolved to blocked IP {ip_str}"
    return True, ""


def validate_url_safe(url: str) -> tuple[bool, str]:
    """Проверить, что URL безопасен для fetch.

    Returns:
        (is_safe, reason). Всегда: scheme, credentials, пустой host, localhost, IP-literal.
        При SSRF — резолв hostname и отказ private/special (loopback, RFC1918, metadata);
        без SSRF — только проверки без DNS.
    """
    if not url:
        return False, "URL is empty"

    try:
        parsed = urlsplit(url)
    except ValueError as e:
        return False, f"Invalid URL: {e}"

    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        return False, f"Scheme '{scheme}' is not allowed"

    if parsed.username or parsed.password:
        return False, "URLs with embedded credentials are not allowed"

    hostname = parsed.hostname
    if not hostname:
        return False, "URL has no hostname"

    hostname_lower = hostname.lower()

    if hostname_lower == "localhost":
        return False, "localhost is not allowed"

    # Прямые IP-literal запрещены
    try:
        ipaddress.ip_address(hostname_lower)
        return False, "Direct IP literals are not allowed"
    except ValueError:
        pass

    # DNS-range отключается с SSRF: ложные срабатывания за fake-ip resolver.
    # Literal-проверки без lookup остаются — scrapling-service не примет то, что backend отверг бы.
    if not settings.ssrf_protection_enabled:
        return True, ""

    # Резолв hostname и проверка IP
    return _resolve_and_check(hostname_lower)
