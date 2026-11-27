"""Ядро интернационализации (i18n).
"""
import gettext
from pathlib import Path
from typing import Iterable, Optional

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

# Каталоги gettext для admin/auth ответов
SUPPORTED_LOCALES = ['ru-RU', 'en-US']
DEFAULT_LOCALE = 'ru-RU'
RUNTIME_FALLBACK_LOCALES = ('ru-RU', 'en-US')

# Путь к файлам переводов
LOCALES_DIR = Path(__file__).parent / 'locales'

# Кэш переводов
_translations = {}
_normalized_locale_cache: dict[str, str] = {}
_locale_fallback_cache: dict[str, list[str]] = {}

_LOCALE_ALIAS_MAP = {
    'en': 'en-US',
    'ru': 'ru-RU',
    'fr': 'fr-FR',
    'ja': 'ja-JP',
    'de': 'de-DE',
    'es': 'es-ES',
    # Устаревшие zh-теги Accept-Language узнаются после normalize;
    # неподдерживаемые → DEFAULT в get_translation / get_locale_from_request.
    'zh-hans': 'zh-CN',
    'zh-cn': 'zh-CN',
    'zh-sg': 'zh-CN',
    'zh-hant': 'zh-Hant',
    'zh-tw': 'zh-TW',
    'zh-hk': 'zh-HK',
    'zh-mo': 'zh-HK',
}


def normalize_locale(locale: Optional[str]) -> Optional[str]:
    if not locale:
        return None

    cleaned = locale.strip().replace('_', '-')
    if not cleaned:
        return None

    cached = _normalized_locale_cache.get(cleaned)
    if cached:
        return cached

    parts = [part for part in cleaned.split('-') if part]
    if not parts:
        return None

    normalized_parts = [parts[0].lower()]
    for part in parts[1:]:
        if len(part) == 4 and part.isalpha():
            normalized_parts.append(part.title())
        elif len(part) in (2, 3) and part.isalpha():
            normalized_parts.append(part.upper())
        else:
            normalized_parts.append(part)

    normalized = _LOCALE_ALIAS_MAP.get('-'.join(normalized_parts).lower(), '-'.join(normalized_parts))
    _normalized_locale_cache[cleaned] = normalized
    return normalized


def _dedupe_preserve_order(locales: Iterable[Optional[str]]) -> list[str]:
    seen = set()
    ordered = []
    for locale in locales:
        normalized = normalize_locale(locale)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        ordered.append(normalized)
    return ordered


def build_locale_fallbacks(locale: Optional[str]) -> list[str]:
    normalized = normalize_locale(locale)
    if not normalized:
        return list(RUNTIME_FALLBACK_LOCALES)

    cached = _locale_fallback_cache.get(normalized)
    if cached:
        return cached.copy()

    fallbacks = [normalized]
    language = normalized.split('-', 1)[0]
    preferred = _LOCALE_ALIAS_MAP.get(language)
    if preferred:
        fallbacks.append(preferred)
    fallbacks.append(language)

    resolved = _dedupe_preserve_order([*fallbacks, *RUNTIME_FALLBACK_LOCALES])
    _locale_fallback_cache[normalized] = resolved
    return resolved.copy()


def parse_accept_language(header_value: str) -> list[str]:
    candidates: list[tuple[float, int, str]] = []
    for index, raw_part in enumerate(header_value.split(',')):
        part = raw_part.strip()
        if not part:
            continue

        locale_part, *params = [segment.strip() for segment in part.split(';')]
        if locale_part == '*':
            continue

        quality = 1.0
        for param in params:
            if not param.startswith('q='):
                continue
            try:
                quality = float(param[2:])
            except ValueError:
                quality = 0.0
            break

        normalized = normalize_locale(locale_part)
        if normalized:
            candidates.append((quality, index, normalized))

    ordered = [locale for _, _, locale in sorted(candidates, key=lambda item: (-item[0], item[1]))]
    return _dedupe_preserve_order(ordered)


def get_translation(locale: str = DEFAULT_LOCALE):
    """Функция перевода для указанной локали"""
    normalized_locale = normalize_locale(locale) or DEFAULT_LOCALE
    gettext_locale = normalized_locale.replace('-', '_')

    if gettext_locale not in [l.replace('-', '_') for l in SUPPORTED_LOCALES]:
        gettext_locale = DEFAULT_LOCALE.replace('-', '_')

    if gettext_locale in _translations:
        return _translations[gettext_locale]

    locale_dir = LOCALES_DIR / gettext_locale / 'LC_MESSAGES'

    try:
        translator = gettext.translation(
            'messages',
            localedir=str(locale_dir.parent.parent),
            languages=[gettext_locale]
        )
        translator.install()
        _translations[gettext_locale] = translator.gettext
        return translator.gettext
    except FileNotFoundError:
        _translations[gettext_locale] = lambda x: x
        return lambda x: x


def _(message: str, locale: str = DEFAULT_LOCALE) -> str:
    """Функция перевода"""
    translator = get_translation(locale)
    return translator(message)


def get_locale_from_request(request: Request) -> str:
    """Извлечь locale из запроса"""
    if hasattr(request.state, 'locale'):
        return request.state.locale

    locale = normalize_locale(request.query_params.get('locale'))
    if locale:
        if locale in SUPPORTED_LOCALES:
            return locale
        # Явная, но неподдерживаемая локаль (напр. zh-CN) → русский по умолчанию.
        return DEFAULT_LOCALE

    accept_language = request.headers.get('accept-language', '')
    for candidate in parse_accept_language(accept_language):
        if candidate in SUPPORTED_LOCALES:
            return candidate

    return DEFAULT_LOCALE


DOCUMENT_PROCESSING_FAILED_MESSAGE = (
    "Document processing failed. Please upload a valid, readable document and try again."
)
DOCUMENT_TEXT_UNREADABLE_MESSAGE = (
    "File content could not be read. Please upload a valid text document encoded as UTF-8."
)
DOCUMENT_TEXT_EMPTY_MESSAGE = (
    "No readable text could be found. Please upload a document that contains readable text."
)
DOCUMENT_TYPE_INVALID_MESSAGE = (
    "File content does not match the selected document type. Please upload a valid, readable document."
)

_DOCUMENT_TEXT_BINARY_SIGNATURES = (
    "invalid_text_binary",
    "binary or unreadable text",
)
_DOCUMENT_TEXT_ENCODING_SIGNATURES = (
    "invalid_text_encoding",
    "not valid utf-8",
    "utf-8 codec can't decode",
    "unicodedecodeerror",
)
_DOCUMENT_TEXT_EMPTY_SIGNATURES = (
    "invalid_text_empty",
    "no readable text content",
    "no chunks generated",
)
_DOCUMENT_INVALID_DOCUMENT_SIGNATURES = (
    "badzipfile",
    "file is not a zip file",
    "package not found",
    "packagenotfounderror",
    "office open xml",
    "no /root object",
    "pdfsyntaxerror",
    "invalid pdf",
    "end-of-file marker",
    "excel file format cannot be determined",
    "not a valid .docx",
)


def _matches_any_signature(message: str, signatures: Iterable[str]) -> bool:
    return any(signature in message for signature in signatures)


def get_document_processing_error_message_id(raw_error: Optional[str]) -> str:
    """Сопоставить сохранённую ошибку обработки с безопасным gettext message id.

    Фоновый процессор пишет сырую причину без локали; API локализует в запросе.
    Маппер возвращает только известные дружелюбные id, без деталей парсера/библиотек.
    """
    normalized_error = " ".join(str(raw_error or "").lower().split())
    if not normalized_error:
        return DOCUMENT_PROCESSING_FAILED_MESSAGE

    if _matches_any_signature(normalized_error, _DOCUMENT_TEXT_EMPTY_SIGNATURES):
        return DOCUMENT_TEXT_EMPTY_MESSAGE
    if _matches_any_signature(normalized_error, _DOCUMENT_TEXT_ENCODING_SIGNATURES):
        return DOCUMENT_TEXT_UNREADABLE_MESSAGE
    if _matches_any_signature(normalized_error, _DOCUMENT_TEXT_BINARY_SIGNATURES):
        return DOCUMENT_TYPE_INVALID_MESSAGE
    if _matches_any_signature(normalized_error, _DOCUMENT_INVALID_DOCUMENT_SIGNATURES):
        return DOCUMENT_TYPE_INVALID_MESSAGE

    return DOCUMENT_PROCESSING_FAILED_MESSAGE


def localize_document_processing_error(
    raw_error: Optional[str], locale: str = DEFAULT_LOCALE
) -> str:
    """Локализованное безопасное сообщение об ошибке обработки документа."""
    return _(get_document_processing_error_message_id(raw_error), locale=locale)


def get_localized_document_processing_error(
    request: Request, raw_error: Optional[str]
) -> str:
    """Локализовать сбой обработки документа по локали текущего запроса."""
    return localize_document_processing_error(
        raw_error, locale=get_locale_from_request(request)
    )


class I18nMiddleware(BaseHTTPMiddleware):
    """i18n middleware на Starlette BaseHTTPMiddleware"""

    async def dispatch(self, request: Request, call_next):
        locale = get_locale_from_request(request)
        request.state.locale = locale
        response = await call_next(request)
        return response
