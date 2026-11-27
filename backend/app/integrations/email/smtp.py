"""Низкоуровневая отправка SMTP (stdlib), без доменной логики Chat."""

from __future__ import annotations

import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Optional

import anyio

from app.core.config import settings
from app.core.logging import safe_error_message

logger = logging.getLogger(__name__)

SMTP_NOT_CONFIGURED_MESSAGE = "SMTP is not configured"
SMTP_SEND_FAILED_MESSAGE = "Could not send the transcript email"
SMTP_TIMEOUT_SECONDS = 20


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
    """Прочитать SMTP_* из окружения на каждый вызов."""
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


async def send_email(
    *,
    recipient: Optional[str],
    subject: str,
    body: str,
) -> None:
    """Отправить plain-text письмо или выбросить типизированную ошибку.

    Raises:
        SmtpNotConfigured: нет SMTP host/sender;
        TranscriptSendFailed: сервер отклонил или нет получателя.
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
    except Exception as error:
        logger.warning(
            "Отправка email не удалась через %s:%s — %s",
            smtp.host,
            smtp.port,
            safe_error_message(error),
        )
        raise TranscriptSendFailed(str(error)) from error
