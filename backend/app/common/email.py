"""Проверка email без внешних зависимостей."""


def is_plausible_email(value: str) -> bool:
    """Структурная проверка email только stdlib.

    Без `email-validator` и без pip на request path: один `@`, непустой local,
    домен с точкой, без пробелов.
    """
    if not isinstance(value, str):
        return False
    if len(value) > 255 or any(char.isspace() for char in value):
        return False
    local, at, domain = value.partition("@")
    if not at or not local or "@" in domain:
        return False
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    labels = domain.split(".")
    if len(labels) < 2 or any(not label for label in labels):
        return False
    # TLD только из цифр (`a@b.123`) — не домен.
    return not labels[-1].isdigit() and len(labels[-1]) >= 2
