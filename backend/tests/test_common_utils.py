"""Юнит-тесты app.common (парсинг дат, clip_text)."""

from datetime import datetime, timezone

import pytest

from app.common import clip_text, parse_iso_datetime


def test_parse_iso_datetime_z_suffix():
    parsed = parse_iso_datetime("2026-01-01T12:00:00Z")
    assert parsed == datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def test_parse_iso_datetime_unencoded_plus_offset():
    # Query-string: '+' → ' '
    parsed = parse_iso_datetime("2026-01-01T12:00:00 08:00")
    assert parsed.utcoffset().total_seconds() == 8 * 3600


def test_parse_iso_datetime_naive_becomes_utc():
    parsed = parse_iso_datetime("2026-01-01T12:00:00")
    assert parsed.tzinfo == timezone.utc


def test_parse_iso_datetime_rejects_garbage():
    with pytest.raises(ValueError, match="since"):
        parse_iso_datetime("not-a-date", field="since")


def test_clip_text_fallback_and_bound():
    assert clip_text("  ", 10, fallback="fallback") == "fallback"
    assert clip_text("abcdefghij", 5) == "abcde"
