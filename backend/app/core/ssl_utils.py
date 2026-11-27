"""Утилиты SSL-контекста для внешних HTTPS-вызовов."""

import ssl
import logging

logger = logging.getLogger(__name__)


def create_ssl_context() -> ssl.SSLContext:
    """Создать стандартный SSL-контекст, терпимый к некорректному закрытию TLS."""
    context = ssl.create_default_context()
    try:
        context.options |= ssl.OP_IGNORE_UNEXPECTED_EOF
    except AttributeError:
        logger.debug("ssl.OP_IGNORE_UNEXPECTED_EOF недоступен")
    return context
