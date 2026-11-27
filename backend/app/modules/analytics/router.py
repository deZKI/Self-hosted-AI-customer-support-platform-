"""Эндпоинты аналитики (#45): плитки, CSV, split исходов.

Три маршрута: /admin/analytics (C4), /admin/stats/overview, /admin/stats/export.csv.
Один резолв видимых agent на запрос.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.router import require_chat_operator
from app.modules.agents.deps import require_agent_for_admin
from app.core.database import get_db
from app.modules.users.models import AdminUser
from app.modules.agents.models import Agent, AgentMember
from app.modules.analytics import service as analytics_service
from app.modules.analytics.service import (
    RANGE_DAYS,
    build_csv,
    build_tile,
    collect_metrics,
    daily_series,
    frozen_metric,
    funnel_summary,
    outcome_split,
    resolve_window,
    top_unanswered,
    window_from_bounds,
    window_label,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1")

#: Плитки консоли по порядку чтения; `build_tile` гарантирует подпись окна.
TILE_METRICS: tuple[str, ...] = (
    "sessions",
    "messages",
    "ai_replies",
    "visitors",
    "leads",
    "handoffs",
    "unanswered",
    "negative_feedback",
    "positive_feedback_rate",
)


async def _visible_agent_ids(
    db: AsyncSession, current_user: AdminUser, agent_id: Optional[str]
) -> list[str]:
    """Agent-ы, доступные админу для аналитики — scope, в котором считаются все числа.

    Явный ``agent_id`` проходит `require_agent_for_admin` (чужой agent — 403 до
    чтения строк), как в списке сессий и очереди #42.
    """
    if agent_id:
        await require_agent_for_admin(db, agent_id, current_user)
        return [agent_id]
    if current_user.role == "super_admin":
        if not current_user.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current admin has no workspace assigned",
            )
        rows = await db.execute(
            select(Agent.id).where(
                Agent.workspace_id == current_user.workspace_id,
                Agent.deleted_at.is_(None),
            )
        )
        return [row[0] for row in rows.all()]
    rows = await db.execute(
        select(AgentMember.agent_id).where(
            AgentMember.admin_user_id == current_user.id
        )
    )
    return [row[0] for row in rows.all()]


def _request_locale(request: Request) -> Optional[str]:
    """Локаль вызывающего: `?locale=`, иначе `Accept-Language`, иначе ru-RU.

    Тот же helper, что у остального API (`i18n.core`): подпись окна совпадает с
    языком консоли, а не всегда с server default.
    """
    from app.i18n.core import get_locale_from_request

    return get_locale_from_request(request)


def _resolve_or_400(
    range_key: Optional[str], request: Request, *, now: Optional[datetime] = None
):
    try:
        window = resolve_window(range_key, now=now)
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"`range` must be one of {', '.join(RANGE_DAYS)}"
                f" (got {range_key!r})"
            ),
        ) from error
    label = window_label(window.days, _request_locale(request))
    return window, label

def _resolve_filters(
    request: Request,
    range_key: Optional[str],
    from_: Optional[str],
    to: Optional[str],
):
    """Окно плиток и экспорта — ровно одна функция резолва.

    Один резолвер окна консоли: плитки и CSV не могут описывать разные периоды.
    При ``from``/``to`` они главнее (предыдущее окно той же длины), иначе ``range``.
    """
    if from_ or to:
        try:
            start = _parse_bound(from_, "from")
            end = _parse_bound(to, "to")
            window = window_from_bounds(start, end)
        except ValueError as error:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(error)
            ) from error
        return window, window_label(window.days, _request_locale(request))
    return _resolve_or_400(range_key, request)


@router.get("/admin/analytics")
async def get_analytics(
    request: Request,
    from_: Optional[str] = Query(None, alias="from"),
    to: Optional[str] = None,
    range: Optional[str] = None,
    agent_id: Optional[str] = None,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Контракт C4: замороженный словарь метрик плюс `window` и `funnel`.

    ``range`` — сокращение консоли; учитывается только без ``from``/``to``,
    оба варианта дают одни числа.
    """
    window, _label = _resolve_filters(request, range, from_, to)

    agent_ids = await _visible_agent_ids(db, current_user, agent_id)
    current = await collect_metrics(db, agent_ids, window.start, window.end)
    previous = await collect_metrics(
        db, agent_ids, window.previous_start, window.previous_end
    )

    metrics = {}
    for name in (
        "sessions",
        "messages",
        "ai_replies",
        "visitors",
        "leads",
        "handoffs",
        "unanswered",
        "positive_feedback_rate",
        "widget_opens",
    ):
        metrics[name] = frozen_metric(
            build_tile(current.get(name), previous.get(name), "")
        )
    return {
        "metrics": metrics,
        "window": window.as_dict(),
        "funnel": funnel_summary(current),
    }


def _parse_bound(value: Optional[str], field: str) -> datetime:
    """Парсит ISO-8601 границу; плохое значение — 400, не 500."""
    if not value:
        raise ValueError(f"`{field}` is required when the other bound is given")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as error:
        raise ValueError(f"`{field}` must be an ISO-8601 timestamp") from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@router.get("/admin/stats/overview")
async def get_stats_overview(
    request: Request,
    from_: Optional[str] = Query(None, alias="from"),
    to: Optional[str] = None,
    range: Optional[str] = None,
    agent_id: Optional[str] = None,
    top_limit: int = Query(5, ge=1, le=20),
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """Payload дашборда: плитки с дельтами **и** окно словами.

    Acceptance box 1 по построению: каждая плитка из `build_tile`, без дельты
    без ``window_label``. Ещё split исходов и top unanswered — один запрос на
    консоль; плитки, экспорт и «что дальше» не расходятся по окну.
    """
    window, label = _resolve_filters(request, range, from_, to)
    agent_ids = await _visible_agent_ids(db, current_user, agent_id)
    current = await collect_metrics(db, agent_ids, window.start, window.end)
    previous = await collect_metrics(
        db, agent_ids, window.previous_start, window.previous_end
    )

    tiles = {
        name: build_tile(current.get(name), previous.get(name), label)
        for name in TILE_METRICS
    }

    return {
        "range": (range or analytics_service.DEFAULT_RANGE),
        "window": {
            **window.as_dict(),
            "days": window.days,
            "label": label,
        },
        "tiles": tiles,
        "funnel": funnel_summary(current),
        "outcome_split": await outcome_split(
            db, agent_ids, window.start, window.end
        ),
        "top_unanswered": await top_unanswered(
            db, agent_ids, window.start, window.end, limit=top_limit
        ),
    }


@router.get("/admin/stats/export.csv")
async def export_stats_csv(
    request: Request,
    from_: Optional[str] = Query(None, alias="from"),
    to: Optional[str] = None,
    range: Optional[str] = None,
    agent_id: Optional[str] = None,
    current_user: AdminUser = Depends(require_chat_operator),
    db: AsyncSession = Depends(get_db),
):
    """`text/csv` + attachment + UTF-8 BOM, те же фильтры, что у плиток.

    Строки — дни окна (с нулями): число строк экспорта сверяется с плиткой,
    а не «сколько дней было активности».
    """
    window, label = _resolve_filters(request, range, from_, to)
    agent_ids = await _visible_agent_ids(db, current_user, agent_id)
    rows = await daily_series(db, agent_ids, window.start, window.end)
    body = build_csv(rows)

    filename = f"basjoo-stats-{window.start.date().isoformat()}_{window.end.date().isoformat()}.csv"
    return Response(
        content=body.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            # BOM в теле; `attachment` заставляет браузер сохранить, а не рендерить.
            # Оба обязательны по issue.
            "Content-Disposition": f'attachment; filename="{filename}"',
            # Те же слова окна, что у плиток. Заголовки HTTP — latin-1, подпись
            # percent-encoded (UTF-8) рядом с ASCII-счётчиком дней.
            "X-Analytics-Window": quote(label, safe=""),
            "X-Analytics-Window-Days": str(int(window.days)
                                          if window.days == int(window.days)
                                          else round(window.days, 1)),
            "Cache-Control": "no-store",
        },
    )
