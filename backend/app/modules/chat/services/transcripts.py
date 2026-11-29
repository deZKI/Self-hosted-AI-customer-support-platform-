"""Рендер транскрипта для email (#41).

Отправка SMTP — ``app.integrations.email``; claim идемпотентности — у Leads.
"""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional

from app.core.config import settings

TRANSCRIPT_MAX_MESSAGES = 500
TRANSCRIPT_SENT = "Transcript sent"
TRANSCRIPT_ALREADY_SENT = "Transcript was already sent"
TRANSCRIPT_NO_CONTACT_EMAIL = "This session has no contact email"


def render_transcript(
    *,
    agent_name: Optional[str],
    session_public_id: str,
    messages: Iterable,
    created_at: Optional[datetime] = None,
    contact_name: Optional[str] = None,
) -> str:
    """Plain-text тело: заголовок, затем строки `role: content`."""
    lines: list[str] = []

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
