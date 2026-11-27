"""Transcript email (#41): plain text по SMTP, ровно один раз на сессию.

Три правила модуля.

* **`aiosmtplib` не зависимость** (см. `backend/requirements.txt`); на request-path
  новую зависимость добавлять нельзя — отправка через stdlib `smtplib` в worker-потоке
  (`anyio.to_thread.run_sync`).
* **Ненастроенный SMTP — состояние конфигурации, не сбой.** `SmtpNotConfigured`
  → 503 с локализованным текстом «SMTP не настроен» / "SMTP is not configured", без 500 и traceback.
* **Exactly once** обеспечивает условный `UPDATE` вызывающего по
  `transcript_sent_at` (`services.lead_service.touch_transcript_sent`); этот модуль
  только рендерит и шлёт, строку сессии не трогает — обход guard повторным вызовом невозможен.
"""

from __future__ import annotations

import logging

from app.core.logging import safe_error_message
import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from typing import Iterable, Optional

import anyio

from app.core.config import settings

logger = logging.getLogger(__name__)

# Точный английский msgid для каталога i18n; маршрут локализует через `i18n.core._`.
# Одна константа — согласованность с тестом и каталогом (runtime-строка не меняется).
SMTP_NOT_CONFIGURED_MESSAGE = "SMTP is not configured"
SMTP_SEND_FAILED_MESSAGE = "Could not send the transcript email"

SMTP_TIMEOUT_SECONDS = 20

# Сколько ходов в plain-text теле. Транскрипт — запись диалога, не выгрузка данных;
# размер, приемлемый для любого почтового сервера.
TRANSCRIPT_MAX_MESSAGES = 500


class SmtpNotConfigured(RuntimeError):
    """SMTP_HOST/SMTP_FROM не заданы; маршрут отвечает 503."""


class TranscriptSendFailed(RuntimeError):
    """SMTP вернул ошибку. Claim снимается, чтобы можно был повторить отправку."""


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    user: str
    password: str
    sender: str
    use_tls: bool

    @property
    def configured(self) -> bool:
        return bool(self.host and self.sender)


def load_smtp_settings() -> SmtpSettings:
    """Прочитать SMTP_* из окружения на каждый вызов.

    Без кэша: после смены переменных и рестарта не нужно сбрасывать process-cache.
    """
    port_raw = (getattr(settings, "smtp_port", "") or "").strip()
    try:
        port = int(port_raw) if port_raw else 587
    except ValueError:
        logger.warning("SMTP_PORT %r не является числом; используется 587", port_raw)
        port = 587

    use_tls_raw = str(getattr(settings, "smtp_use_tls", "true")).strip().lower()
    return SmtpSettings(
        host=(getattr(settings, "smtp_host", "") or "").strip(),
        port=port,
        user=(getattr(settings, "smtp_user", "") or "").strip(),
        password=getattr(settings, "smtp_password", "") or "",
        sender=(getattr(settings, "smtp_from", "") or "").strip()
        or (getattr(settings, "smtp_user", "") or "").strip(),
        use_tls=use_tls_raw not in ("0", "false", "no", "off", ""),
    )


def smtp_is_configured() -> bool:
    return load_smtp_settings().configured


def render_transcript(
    *,
    agent_name: Optional[str],
    session_public_id: str,
    messages: Iterable,
    created_at: Optional[datetime] = None,
    contact_name: Optional[str] = None,
) -> str:
    """Plain-text тело: заголовок, затем строки `role: content`.

    Роли прописаны словами для читаемости в терминале и любом клиенте;
    ответ оператора явно помечен — смысл транскрипта в том, кто что сказал.
    """
    lines: list[str] = []
    from app.core.config import settings

    title = (
        agent_name.strip()
        if isinstance(agent_name, str) and agent_name.strip()
        else settings.app_name
    )
    lines.append(f"{title} — conversation transcript")
    lines.append(f"Session: {session_public_id}")
    if created_at is not None:
        lines.append(f"Started: {created_at.isoformat()}")
    if contact_name:
        lines.append(f"Visitor: {contact_name}")
    lines.append("")
    lines.append("-" * 60)
    lines.append("")

    count = 0
    for message in messages:
        if count >= TRANSCRIPT_MAX_MESSAGES:
            break
        role = getattr(message, "role", None) or "user"
        content = getattr(message, "content", "") or ""
        if role == "assistant":
            if getattr(message, "sender_type", None) == "human":
                label = "Operator"
            else:
                label = title
        elif role == "user":
            label = contact_name or "Visitor"
        else:
            label = "System"
        stamp = getattr(message, "created_at", None)
        prefix = f"[{stamp.isoformat()}] " if stamp is not None else ""
        lines.append(f"{prefix}{label}: {content}")
        lines.append("")
        count += 1

    if count == 0:
        lines.append("(no messages)")
    return "\n".join(lines).rstrip() + "\n"


def build_email(
    smtp: SmtpSettings,
    *,
    recipient: str,
    subject: str,
    body: str,
) -> EmailMessage:
    email = EmailMessage()
    email["From"] = smtp.sender
    email["To"] = recipient
    email["Subject"] = subject
    email.set_content(body)
    return email


def _send_sync(smtp: SmtpSettings, email: EmailMessage) -> None:
    """Блокирующий диалог SMTP. В worker-потоке, не на event loop."""
    if smtp.use_tls:
        context = ssl.create_default_context()
        with smtplib.SMTP(smtp.host, smtp.port, timeout=SMTP_TIMEOUT_SECONDS) as client:
            client.ehlo()
            client.starttls(context=context)
            client.ehlo()
            if smtp.user:
                client.login(smtp.user, smtp.password)
            client.send_message(email)
        return

    with smtplib.SMTP(smtp.host, smtp.port, timeout=SMTP_TIMEOUT_SECONDS) as client:
        client.ehlo()
        if smtp.user:
            client.login(smtp.user, smtp.password)
        client.send_message(email)


async def send_transcript_email(
    *,
    recipient: Optional[str],
    subject: str,
    body: str,
) -> None:
    """Отправить одно plain-text письмо или выбросить типизированную ошибку для маршрута.

    Raises:
        `SmtpNotConfigured` (503), если нет SMTP host/sender;
        `TranscriptSendFailed` (502), если сервер отклонил — вызывающий, занявший
        idempotency-слот, должен его освободить для повтора.
    """
    if not recipient or not recipient.strip():
        raise TranscriptSendFailed("No recipient address for this session")

    smtp = load_smtp_settings()
    if not smtp.configured:
        raise SmtpNotConfigured(SMTP_NOT_CONFIGURED_MESSAGE)

    email = build_email(
        smtp,
        recipient=recipient.strip(),
        subject=subject,
        body=body,
    )

    try:
        await anyio.to_thread.run_sync(_send_sync, smtp, email)
    except Exception as error:  # smtplib raises a wide family of exceptions
        logger.warning(
            "Отправка транскрипта по email не удалась через %s:%s — %s",
            smtp.host,
            smtp.port,
            safe_error_message(error),
        )
        raise TranscriptSendFailed(str(error)) from error
