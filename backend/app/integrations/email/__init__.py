"""Email-транспорт (SMTP), без доменной логики Chat/Leads."""

from app.integrations.email.smtp import (
    SMTP_NOT_CONFIGURED_MESSAGE,
    SMTP_SEND_FAILED_MESSAGE,
    SmtpNotConfigured,
    SmtpSettings,
    TranscriptSendFailed,
    build_email,
    load_smtp_settings,
    send_email,
    smtp_is_configured,
)

__all__ = [
    "SMTP_NOT_CONFIGURED_MESSAGE",
    "SMTP_SEND_FAILED_MESSAGE",
    "SmtpNotConfigured",
    "SmtpSettings",
    "TranscriptSendFailed",
    "build_email",
    "load_smtp_settings",
    "send_email",
    "smtp_is_configured",
]
