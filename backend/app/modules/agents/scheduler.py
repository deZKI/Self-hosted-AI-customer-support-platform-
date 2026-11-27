"""Планировщик purge soft-deleted агентов."""

import logging
from datetime import datetime, timezone
from typing import Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal
from app.modules.agents.models import Agent
from app.modules.agents.repository import AgentRepository
from app.modules.chat.exports import (
    ChatMessageRepository,
    ChatSessionRepository,
)
from app.modules.workspaces.exports import WorkspaceRepository

logger = logging.getLogger(__name__)


def as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if not dt:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class AgentPurgeScheduler:
    """Безвозвратно удаляет агентов после истечения окна восстановления."""

    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.running = False

    def start(self):
        if self.running:
            return
        self.scheduler.start()
        self.running = True
        self.scheduler.add_job(
            self.purge_expired_agents,
            trigger=IntervalTrigger(hours=24),
            id="purge_expired_agents",
            name="Purge expired soft-deleted agents",
            replace_existing=True,
        )

    def stop(self):
        if self.running:
            self.scheduler.shutdown()
            self.running = False

    async def purge_expired_agents(self):
        now = datetime.now(timezone.utc)
        async with AsyncSessionLocal() as db:
            agents_repo = AgentRepository(db)
            agents = [
                agent
                for agent in await agents_repo.list_due_purge()
                if as_utc(agent.purge_after) and as_utc(agent.purge_after) <= now
            ]
            for agent in agents:
                await self._purge_agent(db, agent)
            await db.commit()

    async def _purge_agent(self, db: AsyncSession, agent: Agent):
        sessions = ChatSessionRepository(db)
        messages = ChatMessageRepository(db)
        agents = AgentRepository(db)
        workspaces = WorkspaceRepository(db)

        ids = await sessions.list_ids_for_agent(agent.id)
        if ids:
            await messages.delete_for_sessions(ids)
        await sessions.delete_for_agent(agent.id)
        # URL и документы — у KB, она переживает агента.
        await agents.delete_members_for_agent(agent.id)
        workspace_id = agent.workspace_id
        await agents.delete_agent(agent)
        await workspaces.delete_quota(workspace_id)
        await workspaces.delete_workspace(workspace_id)


agent_purge_scheduler = AgentPurgeScheduler()
