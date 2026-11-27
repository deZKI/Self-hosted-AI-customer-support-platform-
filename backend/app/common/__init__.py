"""Общие утилиты без привязки к доменному модулю."""

from app.common.datetime_parse import parse_iso_datetime
from app.common.email import is_plausible_email
from app.common.limits import LEAD_MESSAGE_MAX_LENGTH, LEAD_NAME_MAX_LENGTH
from app.common.hashing import (
    compute_content_hash,
    compute_item_hash,
    normalise_page_text,
)
from app.common.sql_text import normalized_question_sql
from app.common.files import sanitise_upload_filename
from app.common.sse import sse_event
from app.common.text import clip_text
from app.common.urls import (
    normalize_url,
    normalize_widget_origin,
    validate_safe_ingest_url,
)

__all__ = [
    "normalize_url",
    "normalize_widget_origin",
    "validate_safe_ingest_url",
    "is_plausible_email",
    "LEAD_NAME_MAX_LENGTH",
    "LEAD_MESSAGE_MAX_LENGTH",
    "compute_content_hash",
    "normalise_page_text",
    "compute_item_hash",
    "normalized_question_sql",
    "parse_iso_datetime",
    "clip_text",
    "sanitise_upload_filename",
    "sse_event",
]
