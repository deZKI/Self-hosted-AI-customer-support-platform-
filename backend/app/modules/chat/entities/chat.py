"""Сущности chat-ответа (sources, usage, context)."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class SourceItem(BaseModel):
    """Элемент источника"""

    type: Literal["url", "file"] = Field(..., description="Тип источника")
    title: Optional[str] = Field(None, description="Заголовок")
    url: Optional[str] = Field(None, description="URL (для типа url)")
    snippet: Optional[str] = Field(None, description="Фрагмент сниппета")
    filename: Optional[str] = Field(None, description="Имя файла (для типа file)")


class UsageInfo(BaseModel):
    """Информация об использовании токенов"""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class ContextItem(BaseModel):
    """Элемент контекста"""

    type: Literal["url", "file"] = Field(..., description="Тип")
    url: Optional[str] = Field(None, description="URL (для типа url)")
    title: Optional[str] = Field(None, description="Заголовок")
    filename: Optional[str] = Field(None, description="Имя файла (для типа file)")
    score: float = Field(..., ge=0, le=1, description="Оценка схожести")
