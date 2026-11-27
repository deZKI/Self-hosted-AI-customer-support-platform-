"""Visitor chat attachments (#71) — storage, parsing and the prompt block.

Two jobs, one module, because both halves read the same three facts (where the
bytes live, which types are text, and how much text may enter a prompt):

* **Storage.** ``POST /api/v1/chat/attachments`` writes
  ``<CHAT_ATTACHMENTS_ROOT>/<session_id>/<id>_<safe filename>`` and one
  ``ChatAttachment`` row. Documents are parsed once, at upload time, so a chat
  turn never waits on pdfplumber; images are stored only (no OCR this batch).
* **Prompt material.** ``build_attachment_block`` renders the parsed text of the
  attachments a turn actually references as a labelled UNTRUSTED block. The text
  is *data*: it is wrapped and capped exactly like the host-page context block
  (``build_page_context_block``), never concatenated as instructions.

The cap is per turn, not per file: five 4 MB documents must not produce a 20 MB
prompt, so the total injected characters are bounded and the block says out loud
that the rest was dropped.
"""

from __future__ import annotations

import asyncio
import logging

from app.core.logging import safe_error_message
import os
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import EXT_TO_MIME
from app.modules.chat.models import ChatAttachment
from app.integrations.embeddings.document_parser import DocumentParser
from app.modules.knowledge.document_processor import sanitise_upload_filename

logger = logging.getLogger(__name__)

#: Where the bytes live. Same env-var discipline as ``KB_UPLOAD_ROOT`` so a test
#: (or an operator with a small ``/app/data``) can point it somewhere else.
ATTACHMENTS_ROOT = Path(
    os.environ.get("CHAT_ATTACHMENTS_ROOT", "/app/data/chat_attachments")
)

#: Documents are parsed to text; images are stored only (no OCR this batch).
DOCUMENT_EXTENSIONS = frozenset({"txt", "md", "html", "pdf", "docx", "xlsx"})
IMAGE_EXTENSIONS = frozenset({"png", "jpg", "jpeg"})
ALLOWED_ATTACHMENT_EXTENSIONS = DOCUMENT_EXTENSIONS | IMAGE_EXTENSIONS

#: Hard ceiling on how much attachment text may enter ONE prompt, across every
#: attachment the turn references. Anything past it is replaced by the
#: "omitted for length" line inside the block.
MAX_ATTACHMENT_PROMPT_CHARS = 10000

def _load_attachment_prompt_parts() -> tuple[str, str]:
    """Header + omitted note from attachments.md (split on ---)."""
    from app.modules.chat.prompt_templates import load_chat_prompt

    raw = load_chat_prompt("attachments")
    if "\n---\n" in raw:
        header, omitted = raw.split("\n---\n", 1)
        return header.strip(), omitted.strip()
    return raw, "(Остальное содержимое вложений опущено из‑за ограничения длины.)"


ATTACHMENT_BLOCK_HEADER, ATTACHMENT_OMITTED_NOTE = _load_attachment_prompt_parts()

def attachment_extension(filename: str) -> str:
    """Lower-case extension without the dot; ``""`` when there is none."""
    _, _, suffix = (filename or "").rpartition(".")
    return suffix.strip().lower() if suffix and "." in (filename or "") else ""

def attachment_kind(filename: str) -> str:
    """``image`` for a raster image, ``document`` for everything else."""
    return "image" if attachment_extension(filename) in IMAGE_EXTENSIONS else "document"

def attachment_mime(filename: str) -> Optional[str]:
    ext = attachment_extension(filename)
    if ext == "png":
        return "image/png"
    if ext in ("jpg", "jpeg"):
        return "image/jpeg"
    return EXT_TO_MIME.get(ext)

def attachment_dir(session_db_id: str) -> Path:
    """The one directory a session's files live in."""
    return ATTACHMENTS_ROOT / str(session_db_id)

def storage_path_for(session_db_id: str, attachment_id: str, filename: str) -> Path:
    """``<root>/<session_id>/<id>_<safe filename>`` — the documented layout.

    The id prefix is what makes two visitors uploading ``invoice.pdf`` two files
    instead of one overwritten one.
    """
    return attachment_dir(session_db_id) / f"{attachment_id}_{filename}"

def write_bytes(path: Path, content: bytes) -> str:
    """Write the bytes and return the path as a string (blocking, off-loop)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(content)
    return str(path)

def remove_attachment_files(session_db_ids: Iterable[str]) -> int:
    """Delete the on-disk directories of the given sessions; return file count.

    Best effort by design: the row delete is what the operator asked for, and a
    missing directory (a file that never landed) must not fail the request.
    """
    removed = 0
    for session_db_id in session_db_ids:
        directory = attachment_dir(session_db_id)
        if not directory.is_dir():
            continue
        try:
            for entry in directory.iterdir():
                if entry.is_file():
                    entry.unlink()
                    removed += 1
            directory.rmdir()
        except OSError as error:  # pragma: no cover - defensive
            logger.warning(
                "Не удалось удалить каталог вложений %s: %s", directory, safe_error_message(error)
            )
    return removed

class AttachmentService:
    """Store one upload and parse it. Never embeds, never calls a provider."""

    def __init__(self, parser: DocumentParser | None = None) -> None:
        self._parser = parser or DocumentParser()

    async def store(
        self,
        db: AsyncSession,
        *,
        session_db_id: str,
        filename: str,
        mime: Optional[str],
        content: bytes,
    ) -> ChatAttachment:
        """Insert the row, write the bytes, parse a document, commit.

        ``status`` ends ``parsed`` for a document whose text was extracted,
        ``failed`` when parsing raised (the file is still stored — the operator
        can see what the visitor sent), and stays ``uploaded`` for an image,
        which has nothing to parse.
        """
        # The multipart filename is visitor-controlled: neutralise its path
        # separators and device names before it reaches the DB row or the disk
        # path, exactly like a KB upload. Without this, `../../../../x.txt`
        # escapes ATTACHMENTS_ROOT (the row's id prefix does not stop `..`).
        filename = sanitise_upload_filename(filename)
        if not filename:
            raise ValueError("attachment filename is empty after sanitisation")
        kind = attachment_kind(filename)
        attachment = ChatAttachment(
            session_id=session_db_id,
            kind=kind,
            filename=filename,
            mime=mime or attachment_mime(filename),
            size_bytes=len(content),
            status="uploaded",
        )
        db.add(attachment)
        await db.flush()

        path = storage_path_for(session_db_id, str(attachment.id), filename)
        # A 5 MB write would stall every other request if it ran on the loop.
        await asyncio.to_thread(write_bytes, path, content)

        if kind == "document":
            try:
                text = await asyncio.to_thread(
                    self._parser.parse, str(path), attachment_extension(filename)
                )
            except Exception as error:
                # A parse failure is a normal outcome, not a 500: the visitor
                # still sent the file and the operator can see it.
                logger.info(
                    "Вложение %s (%s) не удалось разобрать: %s",
                    attachment.id,
                    filename,
                    error,
                )
                attachment.status = "failed"
            else:
                attachment.text_content = text or None
                attachment.status = "parsed" if text else "failed"

        await db.commit()
        await db.refresh(attachment)
        return attachment

async def load_turn_attachments(
    db: AsyncSession, session_db_id: str, attachment_ids: Sequence[str]
) -> list[ChatAttachment]:
    """The attachments this turn may use, in the order the client listed them.

    Scoped to the owning session: an id from somebody else's session is simply
    not found, so a turn cannot pull a stranger's document into its prompt. An
    unknown id is dropped rather than raising — the message still gets answered.
    """
    wanted = [str(attachment_id) for attachment_id in attachment_ids if attachment_id]
    if not wanted:
        return []
    rows = (
        await db.execute(
            select(ChatAttachment).where(
                ChatAttachment.id.in_(wanted),
                ChatAttachment.session_id == session_db_id,
            )
        )
    ).scalars().all()
    by_id = {str(row.id): row for row in rows}
    return [by_id[attachment_id] for attachment_id in wanted if attachment_id in by_id]

async def bind_turn_attachments(
    db: AsyncSession,
    session_db_id: str,
    attachment_ids: Sequence[str],
    message_id: int,
) -> int:
    """Stamp the persisted turn's user-message id on its attachments.

    Scoped by session AND only fills rows still unbound, so an id from another
    visitor's session is never touched and re-sending the same id on a later
    turn cannot move the pointer off the first turn that actually carried it.
    Returns the number of rows bound.
    """
    wanted = [str(attachment_id) for attachment_id in attachment_ids if attachment_id]
    if not wanted:
        return 0
    result = await db.execute(
        update(ChatAttachment)
        .where(
            ChatAttachment.id.in_(wanted),
            ChatAttachment.session_id == session_db_id,
            ChatAttachment.message_id.is_(None),
        )
        .values(message_id=message_id)
    )
    return result.rowcount or 0

def build_attachment_block(attachments: Sequence[Any]) -> str:
    """The turn's attachment text as ONE labelled untrusted block ('' when none).

    Same discipline as ``build_page_context_block``: a header that names the
    material as visitor-supplied and not instructions, the text verbatim, and a
    cap. Nothing is stripped from the text (silently deleting a visitor's words
    makes their attachment lie); the label and the cap are the mitigation.
    """
    rendered: list[str] = []
    used = 0
    omitted = False

    for attachment in attachments:
        text = getattr(attachment, "text_content", None)
        if not isinstance(text, str) or not text.strip():
            continue
        filename = str(getattr(attachment, "filename", "") or "attachment")
        body = text.strip()
        remaining = MAX_ATTACHMENT_PROMPT_CHARS - used
        if remaining <= 0:
            omitted = True
            break
        if len(body) > remaining:
            body = body[:remaining]
            omitted = True
        used += len(body)
        rendered.append(f"[Вложение: {filename}]\n{body}")

    if not rendered:
        return ""

    block = ATTACHMENT_BLOCK_HEADER + "\n" + "\n\n".join(rendered)
    if omitted:
        block += "\n" + ATTACHMENT_OMITTED_NOTE
    return block
