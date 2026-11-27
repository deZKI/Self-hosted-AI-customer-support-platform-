"""SQL-хелперы нормализации текста (общие для analytics / chat / knowledge)."""

from sqlalchemy import func


def normalized_question_sql(column):
    """`normalize_text` как SQL: trim, схлопывание пробелов, lowercase."""
    text = func.lower(column)
    for whitespace in ("\t", "\n", "\r"):
        text = func.replace(text, whitespace, " ")
    for _ in range(8):
        text = func.replace(text, "  ", " ")
    return func.trim(text)
