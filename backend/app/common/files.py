"""Безопасные имена файлов для загрузок (без доменной логики)."""

from __future__ import annotations

MAX_UPLOAD_FILENAME_LENGTH = 200
WINDOWS_RESERVED_BASENAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def sanitise_upload_filename(name: str) -> str:
    """Единственное допустимое имя файла для строки БД и файловой системы.

    Убирает управляющие символы (включая NUL), нейтрализует разделители путей,
    префиксует Windows device-имена символом ``_``, схлопывает пробелы,
    сохраняет расширение и ограничивает длину. ``""``, если ничего не осталось.
    """
    cleaned = "".join(
        "_" if ch in "/\\" else ch for ch in str(name or "") if ch.isprintable()
    )
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return ""

    if "." in cleaned:
        stem, _, suffix = cleaned.rpartition(".")
        ext = f".{suffix}" if suffix else ""
    else:
        stem, ext = cleaned, ""

    if stem.strip(" .").upper() in WINDOWS_RESERVED_BASENAMES:
        stem = f"_{stem}"

    return f"{stem[: max(MAX_UPLOAD_FILENAME_LENGTH - len(ext), 0)]}{ext}"
