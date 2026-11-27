"""Вложения чата (#71) — хранение, разбор и блок в промпте.

Две задачи в одном модуле — общие факты: где байты, какие типы — текст,
сколько символов может попасть в промпт.

* **Хранение.** ``POST /api/v1/chat/attachments`` пишет
  ``<CHAT_ATTACHMENTS_ROOT>/<session_id>/<id>_<safe filename>`` и строку
  ``ChatAttachment``. Документы парсятся при загрузке — ход чата не ждёт pdfplumber;
  картинки только хранятся (без OCR в этом батче).
* **Промпт.** ``build_attachment_block`` — разобранный текст вложений хода в
  помеченном UNTRUSTED-блоке. Текст *данные*: обёртка и cap как у host-page context
  (``build_page_context_block``), не как инструкции.

Лимит на ход, не на файл: пять документов по 4 MB не должны дать 20 MB промпта —
общий cap и явная пометка об обрезке.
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
from app.modules.knowledge.services.documents import sanitise_upload_filename

logger = logging.getLogger(__name__)

#: Корень для байтов. Та же дисциплина env, что у ``KB_UPLOAD_ROOT``.
ATTACHMENTS_ROOT = Path(
    os.environ.get("CHAT_ATTACHMENTS_ROOT", "/app/data/chat_attachments")
)

#: Документы → текст; картинки только хранятся (без OCR в этом батче).
DOCUMENT_EXTENSIONS = frozenset({"txt", "md", "html", "pdf", "docx", "xlsx"})
IMAGE_EXTENSIONS = frozenset({"png", "jpg", "jpeg"})
ALLOWED_ATTACHMENT_EXTENSIONS = DOCUMENT_EXTENSIONS | IMAGE_EXTENSIONS

#: Жёсткий потолок текста вложений в ОДНОМ промпте по всем id хода.
#: Остальное — строка «omitted for length» внутри блока.
MAX_ATTACHMENT_PROMPT_CHARS = 10000

def _load_attachment_prompt_parts() -> tuple[str, str]:
    """Заголовок и примечание об обрезке из attachments.md (разделитель ---)."""
    from app.modules.chat.prompt_templates import load_chat_prompt

    raw = load_chat_prompt("attachments")
    if "\n---\n" in raw:
        header, omitted = raw.split("\n---\n", 1)
        return header.strip(), omitted.strip()
    return raw, "(Остальное содержимое вложений опущено из‑за ограничения длины.)"


ATTACHMENT_BLOCK_HEADER, ATTACHMENT_OMITTED_NOTE = _load_attachment_prompt_parts()

def attachment_extension(filename: str) -> str:
    """Расширение в lower-case без точки; ``""``, если нет."""
    _, _, suffix = (filename or "").rpartition(".")
    return suffix.strip().lower() if suffix and "." in (filename or "") else ""

def attachment_kind(filename: str) -> str:
    """``image`` для растра, ``document`` для остального."""
    return "image" if attachment_extension(filename) in IMAGE_EXTENSIONS else "document"

def attachment_mime(filename: str) -> Optional[str]:
    ext = attachment_extension(filename)
    if ext == "png":
        return "image/png"
    if ext in ("jpg", "jpeg"):
        return "image/jpeg"
    return EXT_TO_MIME.get(ext)

def attachment_dir(session_db_id: str) -> Path:
    """Каталог файлов одной сессии."""
    return ATTACHMENTS_ROOT / str(session_db_id)

def storage_path_for(session_db_id: str, attachment_id: str, filename: str) -> Path:
    """``<root>/<session_id>/<id>_<safe filename>`` — задокументированный layout.

    Префикс id — чтобы два ``invoice.pdf`` от разных посетителей не перезаписали друг друга.
    """
    return attachment_dir(session_db_id) / f"{attachment_id}_{filename}"

def write_bytes(path: Path, content: bytes) -> str:
    """Записать байты и вернуть путь строкой (блокирующе, вне loop)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(content)
    return str(path)

def remove_attachment_files(session_db_ids: Iterable[str]) -> int:
    """Удалить on-disk каталоги сессий; вернуть число файлов.

    Best effort: DELETE строк — то, что просил оператор; нет каталога — не 500.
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
    """Один upload и разбор. Без эмбеддингов и вызовов провайдера."""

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
        """Строка, запись байтов, разбор документа, commit.

        ``status``: ``parsed`` при извлечённом тексте, ``failed`` при ошибке
        разбора (файл сохранён — оператор видит, что прислали), ``uploaded`` у
        картинки без парсинга.
        """
        # Имя из multipart под контролем посетителя — нейтрализуем path, как у KB upload.
        # Без этого `../../../../x.txt` выходит за ATTACHMENTS_ROOT (префикс id не ловит `..`).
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
        # Запись 5 MB на loop заблокировала бы остальные запросы.
        await asyncio.to_thread(write_bytes, path, content)

        if kind == "document":
            try:
                text = await asyncio.to_thread(
                    self._parser.parse, str(path), attachment_extension(filename)
                )
            except Exception as error:
                # Ошибка разбора — норма, не 500: файл и оператор его видят.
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
    """Вложения хода в порядке id от клиента.

    Scope сессии-владельца: чужой id не найден — чужой документ не попадёт в промпт.
    Неизвестный id отбрасывается без raise — ответ на сообщение всё равно идёт.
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
    """Проставить id user-сообщения хода на его вложениях.

    Scope сессии + только ещё не привязанные: чужой id не трогаем; повтор id
    на позднем ходе не сдвигает указатель с первого несущего ход.
    Returns:
        Число привязанных строк.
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
    """Текст вложений хода в ОДНОМ untrusted-блоке ('' если пусто).

    Как ``build_page_context_block``: заголовок «данные посетителя, не инструкции»,
    текст дословно, cap. Слова не вырезаем — cap и подпись смягчают риск.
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