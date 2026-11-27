"""Вспомогательные функции SSE для streaming-эндпоинтов."""

import json
from typing import Any


def sse_event(event: str, data: dict[str, Any]) -> str:
    """Сформировать payload Server-Sent Events."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"