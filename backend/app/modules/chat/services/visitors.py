"""Идентичность посетителя (#46) и удаление данных (GDPR-запрос)."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
from typing import Any, Dict, Optional, Sequence, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.encryption import decrypt_api_key
from app.modules.chat.repositories.visitor_repository import VisitorDataRepository

logger = logging.getLogger(__name__)

IDENTITY_MISMATCH = "identity_mismatch"
DIGEST_HEX_LENGTH = 64
SEPARATOR = ":"
MAX_EMAIL_LENGTH = 254
MAX_VISITOR_ID_LENGTH = MAX_EMAIL_LENGTH + 1 + DIGEST_HEX_LENGTH

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class VisitorIdentity:
    """HMAC-подпись visitor_id: ``{email}:{digest}``."""

    @staticmethod
    def normalize_email(email: str) -> str:
        return (email or "").strip().lower()

    @staticmethod
    def compute_digest(secret: str, email: str) -> str:
        return hmac.new(
            (secret or "").encode("utf-8"),
            VisitorIdentity.normalize_email(email).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    @staticmethod
    def build(secret: str, email: str) -> str:
        normalized = VisitorIdentity.normalize_email(email)
        return f"{normalized}{SEPARATOR}{VisitorIdentity.compute_digest(secret, normalized)}"

    @staticmethod
    def split(visitor_id: Optional[str]) -> Optional[Tuple[str, str]]:
        if not isinstance(visitor_id, str):
            return None
        value = visitor_id.strip()
        if len(value) > MAX_VISITOR_ID_LENGTH:
            return None
        email, separator, digest = value.rpartition(SEPARATOR)
        if not separator or not email or not digest:
            return None
        if not _EMAIL_RE.match(email):
            return None
        if len(digest) != DIGEST_HEX_LENGTH:
            return None
        if any(c not in "0123456789abcdef" for c in digest.lower()):
            return None
        return email, digest.lower()

    @staticmethod
    def _constant_time_equal(presented: str, expected: str) -> bool:
        return hmac.compare_digest(
            hashlib.sha256(presented.encode("utf-8")).digest(),
            hashlib.sha256(expected.encode("utf-8")).digest(),
        )

    @staticmethod
    def agent_secret(agent: object) -> Optional[str]:
        stored = getattr(agent, "identity_secret", None)
        if not stored:
            return None
        secret = decrypt_api_key(stored)
        if not secret:
            logger.error(
                "У агента %s identity_secret не удалось расшифровать; "
                "подписанные идентичности недоступны, пока секрет не будет введён заново",
                getattr(agent, "id", "?"),
                extra={
                    "event": "visitor.identity.secret_unavailable",
                    "agent_id": getattr(agent, "id", None),
                },
            )
            return None
        return secret

    @classmethod
    def required(cls, agent: object) -> bool:
        return cls.agent_secret(agent) is not None

    @classmethod
    def verify(cls, agent: object, visitor_id: Optional[str]) -> bool:
        secret = cls.agent_secret(agent)
        if secret is None:
            return True
        parts = cls.split(visitor_id)
        if parts is None:
            return False
        email, presented = parts
        return cls._constant_time_equal(presented, cls.compute_digest(secret, email))

    @classmethod
    def verified_email(cls, agent: object, visitor_id: Optional[str]) -> Optional[str]:
        secret = cls.agent_secret(agent)
        if secret is None:
            return None
        if not cls.verify(agent, visitor_id):
            return None
        parts = cls.split(visitor_id)
        return parts[0] if parts else None

    @classmethod
    def is_signed(cls, visitor_id: Optional[str]) -> bool:
        return cls.split(visitor_id) is not None


async def delete_visitor_data(
    db: AsyncSession,
    *,
    visitor_id: str,
    agent_ids: Sequence[str],
    email: Optional[str] = None,
) -> Dict[str, Any]:
    """Удалить строки посетителя; commit — у вызывающего (admin router)."""
    result = await VisitorDataRepository(db).delete_visitor_rows(
        visitor_id=visitor_id,
        agent_ids=agent_ids,
        email=email,
    )
    logger.warning(
        "Данные посетителя удалены: sessions=%s messages=%s leads=%s feedback=%s "
        "attachments=%s agents=%s (по запросу администратора)",
        result["sessions"],
        result["messages"],
        result["leads"],
        result["feedback"],
        result["attachments"],
        len(agent_ids),
        extra={"event": "visitor.data.deleted", "results_count": result["sessions"]},
    )
    return result


# Публичные имена для exports / deps (методы VisitorIdentity).
normalize_email = VisitorIdentity.normalize_email
compute_identity_digest = VisitorIdentity.compute_digest
build_visitor_identity = VisitorIdentity.build
split_visitor_identity = VisitorIdentity.split
agent_identity_secret = VisitorIdentity.agent_secret
identity_required = VisitorIdentity.required
verify_visitor_identity = VisitorIdentity.verify
verified_identity_email = VisitorIdentity.verified_email
is_signed_identity = VisitorIdentity.is_signed
