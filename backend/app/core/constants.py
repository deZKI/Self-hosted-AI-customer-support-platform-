"""
Общие константы приложения.

Централизованные лимиты и значения конфигурации для backend.
Модуль импортируется без побочных эффектов.
"""

# --- Лимиты размера тела ---
DEFAULT_BODY_SIZE_LIMIT = 10 * 1024 * 1024  # 10 MiB — глобально для маршрутов без upload
MAX_FILE_SIZE = 20 * 1024 * 1024  # 20 MiB — лимит на один файл при загрузке
MAX_FILES_PER_UPLOAD = 5  # макс. файлов в одном upload-запросе
MULTIPART_OVERHEAD = 5 * 1024 * 1024  # 5 MiB — запас на multipart-метаданные
FILE_UPLOAD_BODY_LIMIT = (
    MAX_FILES_PER_UPLOAD * MAX_FILE_SIZE + MULTIPART_OVERHEAD
)  # 105 MiB — лимит тела для маршрута upload файлов

# --- Виджет ---
# Акцент консоли — `hsl(48 96% 49%)`, жёлтый логотипа — объявлен один раз на backend.
# Единый источник значения: `frontend/src/index.css` (`--color-accent-primary`);
# эта константа, дефолт `Agent.widget_color`, `DEFAULT_ACCENT` виджета и
# `DEFAULT_WIDGET_COLOR` в настройках должны совпадать (контракт C1,
# `backend/tests/test_widget_palette.py` это проверяет).
DEFAULT_WIDGET_COLOR = "#F9CA02"

# --- Загрузка файлов ---
ALLOWED_EXTENSIONS = frozenset({"txt", "md", "html", "pdf", "docx", "xlsx"})

EXT_TO_MIME = {
    "txt": "text/plain",
    "md": "text/markdown",
    "html": "text/html",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}