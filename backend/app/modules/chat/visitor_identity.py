"""Подписанная идентичность посетителя (#46) — HMAC-SHA256 по email.

Проблема: `visitor_id` был случайной строкой из браузера (`localStorage`, query).
Транскрипт привязан, но не к человеку — утечка значения открывает чужую историю,
новое устройство — пустой старт.

Решение минимальное: при `agent.identity_secret` принимается только

    {email}:{hmac_sha256(secret, email)}          (lower-case hex)

от **хост-приложения** после логина → `window.Basjoo.identify({email, hash})`.
Секрета в браузере нет — нельзя подделать чужой email. Подписанное значение *есть*
`visitor_id`; `chat_sessions.visitor_id` уже ключ истории: тот же email на втором
устройстве — те же строки без join и учёток.

Модуль отвечает за:

* точный формат (одно место — виджет, тесты, документация не расходятся);
* сравнение в constant-time — timing oracle недопустим;
* без FastAPI и БД: роутер решает, что значит отказ.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
from typing import Optional, Tuple

from app.core.encryption import decrypt_api_key

logger = logging.getLogger(__name__)

#: Машинный код отклонения. `detail`/SSE `code` и виджет мапят на текст.
IDENTITY_MISMATCH = "identity_mismatch"

#: `hmac_sha256(secret, email)` в lower-case hex.
DIGEST_HEX_LENGTH = 64

#: `email:digest` — разделитель последний colon (email в local part может содержать `:`).
SEPARATOR = ":"

#: RFC 5321 — адрес до 254 символов; 254 + 1 + 64 — макс. длина identity.
#: Размер `chat_sessions.visitor_id` от этого.
MAX_EMAIL_LENGTH = 254
MAX_VISITOR_ID_LENGTH = MAX_EMAIL_LENGTH + 1 + DIGEST_HEX_LENGTH

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

def normalize_email(email: str) -> str:
    """Каноническая форма для HMAC: trim, lower-case.

    Схлопывание регистра только здесь — `Ada@Example.com` и `ada@example.com`
    один посетитель. Хост и виджет шлют как набрано; стабильность на сервере.
    """
    return (email or "").strip().lower()

def compute_identity_digest(secret: str, email: str) -> str:
    """`hmac_sha256(secret, normalized_email)` в lower-case hex."""
    return hmac.new(
        (secret or "").encode("utf-8"),
        normalize_email(email).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

def build_visitor_identity(secret: str, email: str) -> str:
    """Значение, которое доверенный сервер отдаёт виджету для этого email."""
    normalized = normalize_email(email)
    return f"{normalized}{SEPARATOR}{compute_identity_digest(secret, normalized)}"

def split_visitor_identity(visitor_id: Optional[str]) -> Optional[Tuple[str, str]]:
    """``(email, digest)`` для корректной формы, иначе ``None``.

    Только форма — без проверки digest. Отдельно от верификации: «похоже на
    подписанный формат?» без сравнения.
    """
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
    if any(character not in "0123456789abcdef" for character in digest.lower()):
        return None
    return email, digest.lower()

def _constant_time_equal(presented: str, expected: str) -> bool:
    """Сравнение hex-дайджестов без утечки *чем* они отличаются.

    `hmac.compare_digest` по строкам сходит с длины при несовпадении — oracle по длине.
    Хешируем обе стороны — фиксированный размер, одинаковая стоимость.
    """
    return hmac.compare_digest(
        hashlib.sha256(presented.encode("utf-8")).digest(),
        hashlib.sha256(expected.encode("utf-8")).digest(),
    )

def agent_identity_secret(agent: object) -> Optional[str]:
    """Расшифрованный HMAC-секрет агента или ``None``, если не настроен.

    Хранится Fernet (как `api_key`). Нечитаемый секрет = unconfigured **с логом**:
    молча принимать unsigned после сбоя расшифровки — та же уязвимость, что и 500
    на каждый чат.
    """
    stored = getattr(agent, "identity_secret", None)
    if not stored:
        return None
    secret = decrypt_api_key(stored)
    if not secret:
        logger.error(
            "У агента %s identity_secret не удалось расшифровать; "
            "подписанные идентичности посетителей недоступны, пока секрет не будет введён заново",
            getattr(agent, "id", "?"),
            extra={"event": "visitor.identity.secret_unavailable", "agent_id": getattr(agent, "id", None)},
        )
        return None
    return secret

def identity_required(agent: object) -> bool:
    """Принимает ли агент только подписанные identity."""
    return agent_identity_secret(agent) is not None

def verify_visitor_identity(agent: object, visitor_id: Optional[str]) -> bool:
    """Корректна ли подпись `visitor_id` для этого агента?

    Без секрета нечего проверять — анонимный путь как до #46, поэтому ``True``.
    """
    secret = agent_identity_secret(agent)
    if secret is None:
        return True
    parts = split_visitor_identity(visitor_id)
    if parts is None:
        return False
    email, presented = parts
    return _constant_time_equal(presented, compute_identity_digest(secret, email))

def verified_identity_email(agent: object, visitor_id: Optional[str]) -> Optional[str]:
    """Email за *проверенной* identity или ``None``.

    Для мест, где нужен email, а не opaque id (удаление посетителя, лиды без сессии).
    Непроверенное значение не расширяет радиус удаления.

    «Verified» — криптографически: без секрета `verify_visitor_identity` даёт ``True``,
    но это «нечего проверять», не «email доказан». Отдавать адрес в этом случае
    позволило бы подставить `someone@example.com:` + 64 hex и снести чужие лиды.
    """
    secret = agent_identity_secret(agent)
    if secret is None:
        return None
    if not verify_visitor_identity(agent, visitor_id):
        return None
    parts = split_visitor_identity(visitor_id)
    return parts[0] if parts else None

def is_signed_identity(visitor_id: Optional[str]) -> bool:
    """Только проверка формы — тесты и admin lead sweep."""
    return split_visitor_identity(visitor_id) is not None