"""Bundle of repositories bound to a single session."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.database.repositories.audit import AuditRepository
from app.database.repositories.groups import GroupRepository
from app.database.repositories.memories import MemoryRepository
from app.database.repositories.messages import MessageRepository
from app.database.repositories.request_logs import RequestLogRepository
from app.database.repositories.scheduled_tasks import ScheduledTaskRepository
from app.database.repositories.usage import UsageRepository
from app.database.repositories.users import UserRepository
from app.database.repositories.web_sessions import WebSessionRepository


class Repositories:
    """Convenience container constructed per session/transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.users = UserRepository(session)
        self.groups = GroupRepository(session)
        self.messages = MessageRepository(session)
        self.memories = MemoryRepository(session)
        self.usage = UsageRepository(session)
        self.audit = AuditRepository(session)
        self.request_logs = RequestLogRepository(session)
        self.scheduled_tasks = ScheduledTaskRepository(session)
        self.web_sessions = WebSessionRepository(session)
