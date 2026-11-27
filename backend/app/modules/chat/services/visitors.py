"""Идентичность посетителя и удаление данных (GDPR)."""

from __future__ import annotations

from app.modules.chat.services.visitor_deletion import delete_visitor_data
from app.modules.chat.services.visitor_identity import (
    DIGEST_HEX_LENGTH,
    IDENTITY_MISMATCH,
    agent_identity_secret,
    build_visitor_identity,
    compute_identity_digest,
    identity_required,
    is_signed_identity,
    normalize_email,
    split_visitor_identity,
    verified_identity_email,
    verify_visitor_identity,
)

__all__ = [
    "IDENTITY_MISMATCH",
    "DIGEST_HEX_LENGTH",
    "normalize_email",
    "compute_identity_digest",
    "build_visitor_identity",
    "split_visitor_identity",
    "agent_identity_secret",
    "identity_required",
    "verify_visitor_identity",
    "verified_identity_email",
    "is_signed_identity",
    "delete_visitor_data",
]
