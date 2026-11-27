"""SSRF — переключатель, по умолчанию ВЫКЛ.

Почему файл: резолвер (sing-box, clash, корп. split DNS) отдаёт fake-ip / ULA
для публичных сайтов. При жёсткой проверке resolved IP любой fetch режется как
«Resolved to blocked IP» — на Mac `utun6` дал `github.com -> … ULA`, сайт
недоступен, хотя `curl` в контейнере 200.

Обе половины:
* default (без env) — hostname с ULA/private принимается;
* `SSRF_PROTECTION_ENABLED=true` — тот же hostname отклоняется.

Гигиена ввода (scheme, credentials, пустой host) в ОБОИХ режимах; без DNS, так
что выключение SSRF не отключает эти проверки.
"""

import pytest

import app.integrations.crawler.url_safety as url_safety


def _settings_with(monkeypatch, enabled: bool):
    """Point the module's settings at the requested flag value.

    Patch the very object `url_safety` imported, not `config.settings`: other
    suites reload `config`, which rebinds `config.settings` to a fresh instance
    while this module keeps the old reference.
    """
    monkeypatch.setattr(
        url_safety.settings, "ssrf_protection_enabled", enabled, raising=True
    )
    return url_safety.settings


def test_default_is_disabled():
    """Дефолт поставки — off, а не просто перекрываемый."""
    from app.core.config import Settings

    assert Settings().ssrf_protection_enabled is False


def test_disabled_accepts_host_resolving_into_private_space(monkeypatch):
    """Репортированный баг: публичный сайт с ULA fetch'ится."""
    _settings_with(monkeypatch, False)
    monkeypatch.setattr(
        url_safety,
        "_resolve_and_check",
        lambda hostname: (False, "Resolved to blocked IP fd27:712::c600:22"),
        raising=True,
    )

    safe, reason = url_safety.validate_url_safe("https://github.com/haoyiyin/basjoo")

    assert safe is True, reason


def test_enabled_still_rejects_private_resolution(monkeypatch):
    """Обратная сторона: включение переключателя возвращает guard."""
    _settings_with(monkeypatch, True)
    monkeypatch.setattr(
        url_safety,
        "_resolve_and_check",
        lambda hostname: (False, "Resolved to blocked IP fd27:712::c600:22"),
        raising=True,
    )

    safe, reason = url_safety.validate_url_safe("https://github.com/haoyiyin/basjoo")

    assert safe is False
    assert "fd27:712::c600:22" in reason


def test_direct_ip_literal_rejected_in_both_modes(monkeypatch):
    """Литеральные проверки без DNS — активны и при SSRF off."""
    for enabled in (False, True):
        _settings_with(monkeypatch, enabled)
        safe, reason = url_safety.validate_url_safe("http://93.184.216.34/")
        assert safe is False, f"accepted IP literal with ssrf={enabled}"
        assert "Direct IP literals" in reason


def test_localhost_rejected_in_both_modes(monkeypatch):
    for enabled in (False, True):
        _settings_with(monkeypatch, enabled)
        safe, reason = url_safety.validate_url_safe("http://localhost:6379/")
        assert safe is False, f"accepted localhost with ssrf={enabled}"
        assert "localhost" in reason


@pytest.mark.parametrize(
    "url,expected_fragment",
    [
        ("ftp://example.com/file", "Scheme"),
        ("https://user:pw@example.com/", "credentials"),
        ("", "empty"),
    ],
)
def test_input_hygiene_holds_in_both_modes(monkeypatch, url, expected_fragment):
    """Выключение SSRF не должно превращать валидатор в no-op."""
    for enabled in (False, True):
        _settings_with(monkeypatch, enabled)
        safe, reason = url_safety.validate_url_safe(url)
        assert safe is False, f"accepted {url!r} with ssrf={enabled}"
        assert expected_fragment.lower() in reason.lower(), (url, enabled, reason)
