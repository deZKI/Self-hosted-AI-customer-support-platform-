"""SSRF checks for operator-supplied LLM base URLs."""

from __future__ import annotations

import ipaddress
import logging
import socket
from urllib.parse import urlsplit

from app.core.config import settings

logger = logging.getLogger(__name__)

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_METADATA_HOSTS = frozenset(
    {
        "metadata.google.internal",
        "metadata.google.com",
        "169.254.169.254",
        "metadata",
        "metadata.azure.com",
    }
)


def _trusted_hosts() -> set[str]:
    raw = getattr(settings, "llm_trusted_base_url_hosts", "") or ""
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


def _is_unsafe_ip(host: str) -> bool:
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if addr in ipaddress.ip_network("198.18.0.0/15"):
        return False
    if addr.is_loopback or addr.is_private:
        return True
    if addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return True
    return False


def validate_llm_base_url(url: str) -> tuple[bool, str]:
    """Validate that an LLM base URL is safe to call with Authorization.

    Always rejects empty URLs, non-http(s) schemes, embedded credentials,
    cloud metadata hosts and bare IP literals. Private / loopback hosts are
    allowed only when listed in ``LLM_TRUSTED_BASE_URL_HOSTS`` (local LLMs).
    When ``ssrf_protection_enabled`` is on, resolved DNS addresses are also
    checked against private ranges (unless the hostname is trusted).
    """
    if not url or not str(url).strip():
        return False, "LLM base URL is empty"

    try:
        parsed = urlsplit(url.strip())
    except ValueError as error:
        return False, f"Invalid LLM base URL: {error}"

    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        return False, f"Scheme '{scheme}' is not allowed for LLM base URL"

    if parsed.username or parsed.password:
        return False, "LLM base URL must not contain embedded credentials"

    hostname = parsed.hostname
    if not hostname:
        return False, "LLM base URL has no hostname"

    hostname_lower = hostname.lower()
    trusted = _trusted_hosts()

    if hostname_lower in _METADATA_HOSTS or hostname_lower.endswith(".metadata.google.internal"):
        return False, "Cloud metadata endpoints are not allowed"

    if hostname_lower in trusted:
        return True, ""

    if hostname_lower == "localhost":
        return False, "localhost is not allowed unless listed in LLM_TRUSTED_BASE_URL_HOSTS"

    try:
        ipaddress.ip_address(hostname_lower)
        return False, "Direct IP literals are not allowed for LLM base URL"
    except ValueError:
        pass

    if not settings.ssrf_protection_enabled:
        return True, ""

    try:
        infos = socket.getaddrinfo(hostname_lower, None)
    except OSError as error:
        return False, f"DNS resolution failed: {error}"

    for _, _, _, _, sockaddr in infos:
        ip_str = sockaddr[0]
        if _is_unsafe_ip(ip_str):
            return False, f"Resolved to blocked IP {ip_str}"
    return True, ""
