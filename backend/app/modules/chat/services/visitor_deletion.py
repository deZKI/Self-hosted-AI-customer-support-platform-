"""Удаление данных посетителя в один клик (#46) — GDPR-образный запрос.

`DELETE /admin/visitors/{visitor_id}` снимает всё, что принадлежит посетителю
на видимых агентам: транскрипты, сессии, лиды, оценки на его сообщениях.

Три решения:

* **Одна транзакция, явные DELETE.** В схеме нет ``ON DELETE CASCADE`` на этих
  таблицах. Сначала дети — лиды и сообщения, потом сессии.
* **Верификация по rowcount.** Каждый счётчик — `rowcount` того DELETE.
* **Scope workspace вызывающего.** Чужой workspace → 0 строк и 404.

Commit — у вызывающего маршрута.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.repositories.visitor_repository import VisitorDataRepository

logger = logging.getLogger(__name__)


async def delete_visitor_data(
    db: AsyncSession,
    *,
    visitor_id: str,
    agent_ids: Sequence[str],
    email: Optional[str] = None,
) -> Dict[str, Any]:
    """Удалить строки посетителя и вернуть счётчики (без commit)."""
    result = await VisitorDataRepository(db).delete_visitor_rows(
        visitor_id=visitor_id,
        agent_ids=agent_ids,
        email=email,
    )
    logger.warning(
        "Данные посетителя удалены: sessions=%s messages=%s leads=%s feedback=%s "
        "attachments=%s agents=%s (по запросу администратора)",
        result["sessions"],
        result["messages"],
        result["leads"],
        result["feedback"],
        result["attachments"],
        len(agent_ids),
        extra={"event": "visitor.data.deleted", "results_count": result["sessions"]},
    )
    return result
