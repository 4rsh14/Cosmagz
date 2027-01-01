"""System-level metrics for dashboards and the /stats admin command."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database.base import utcnow
from app.database.models import Group, Message, RequestLog, User
from app.database.repositories.bundle import Repositories
from app.utils.logging_setup import get_logger
from app.utils.text import format_display_name

logger = get_logger(__name__)


class MetricsService:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def snapshot(self) -> dict[str, Any]:
        """Aggregate metrics; safe to call from a dashboard loop."""
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            now = utcnow()
            today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            active_users_24h = await repos.users.count_active_since(now - timedelta(days=1))
            active_users = await repos.users.count_active_since(now - timedelta(days=7))
            usage_totals = await repos.usage.totals()
            request_counts = await repos.request_logs.counts()

            # Active users who actually sent AI requests
            ai_users_total = (
                await session.execute(
                    select(func.count(func.distinct(RequestLog.user_telegram_id)))
                    .where(RequestLog.user_telegram_id.is_not(None))
                )
            ).scalar() or 0

            ai_users_7d = (
                await session.execute(
                    select(func.count(func.distinct(RequestLog.user_telegram_id)))
                    .where(
                        RequestLog.user_telegram_id.is_not(None),
                        RequestLog.created_at >= (now - timedelta(days=7)),
                    )
                )
            ).scalar() or 0

            ai_users_24h = (
                await session.execute(
                    select(func.count(func.distinct(RequestLog.user_telegram_id)))
                    .where(
                        RequestLog.user_telegram_id.is_not(None),
                        RequestLog.created_at >= (now - timedelta(days=1)),
                    )
                )
            ).scalar() or 0

            # Real user activity from RequestLog joined with User profile
            top_user_rows = (
                await session.execute(
                    select(
                        RequestLog.user_telegram_id,
                        User.id.label("db_user_id"),
                        User.username,
                        User.first_name,
                        User.last_name,
                        func.count(RequestLog.id).label("requests"),
                        func.coalesce(
                            func.sum(case((RequestLog.success.is_(True), 1), else_=0)), 0
                        ).label("successful"),
                    )
                    .outerjoin(User, User.telegram_user_id == RequestLog.user_telegram_id)
                    .where(RequestLog.user_telegram_id.is_not(None))
                    .group_by(
                        RequestLog.user_telegram_id,
                        User.id,
                        User.username,
                        User.first_name,
                        User.last_name,
                    )
                    .order_by(func.count(RequestLog.id).desc())
                    .limit(10)
                )
            ).all()

            if top_user_rows:
                top_active_users = []
                for row in top_user_rows:
                    display = (
                        format_display_name(row.first_name, row.last_name)
                        or row.username
                        or str(row.user_telegram_id)
                    )
                    top_active_users.append({
                        "user_id": row.db_user_id or row.user_telegram_id,
                        "telegram_user_id": row.user_telegram_id,
                        "username": row.username,
                        "first_name": row.first_name,
                        "display_name": display,
                        "requests": int(row.requests),
                        "successful": int(row.successful),
                    })
            else:
                top_users = await repos.usage.top_users_by_requests(limit=10)
                top_active_users = [
                    {
                        "user_id": uid,
                        "telegram_user_id": uid,
                        "username": None,
                        "first_name": None,
                        "display_name": f"User {uid}",
                        "requests": req,
                        "successful": req,
                    }
                    for uid, req in top_users
                ]

            total_groups = await repos.groups.count_all()
            groups_by_type = await repos.groups.count_by_type()
            messages_processed = await repos.messages.count_all()
            messages_today = await repos.messages.count_since(today_start)
            latency_data = await repos.request_logs.latency_stats()
            models_data = await repos.request_logs.model_breakdown()

            snapshot: dict[str, Any] = {
                "total_users": await repos.users.count_all(),
                "active_users_24h": active_users_24h,
                "active_users_7d": active_users,
                "ai_users_total": int(ai_users_total),
                "ai_users_7d": int(ai_users_7d),
                "ai_users_24h": int(ai_users_24h),
                "total_groups": total_groups,
                "groups_by_type": groups_by_type,
                "messages_processed": messages_processed,
                "messages_today": messages_today,
                "ai_requests": request_counts["total"],
                "successful_requests": request_counts["successful"],
                "failed_requests": request_counts["failed"],
                "latency": latency_data,
                "models": models_data,
                "total_tokens": usage_totals["total_tokens"],
                "tokens_in": usage_totals["tokens_in"],
                "tokens_out": usage_totals["tokens_out"],
                "usage_by_plan": await repos.users.count_by_tier(),
                "memories_by_scope": await repos.memories.count_all_by_scope(),
                "top_active_users": top_active_users,
            }
            return snapshot

    async def top_active_groups(self, limit: int = 10) -> list[dict[str, Any]]:
        async with self._sessionmaker() as session:
            # 1. AI requests per group (chat_id < 0)
            req_rows = (
                await session.execute(
                    select(
                        RequestLog.chat_id,
                        Group.title,
                        func.count(RequestLog.id).label("requests"),
                        func.coalesce(
                            func.sum(case((RequestLog.success.is_(True), 1), else_=0)), 0
                        ).label("successful"),
                    )
                    .outerjoin(Group, Group.telegram_chat_id == RequestLog.chat_id)
                    .where(RequestLog.chat_id < 0)
                    .group_by(RequestLog.chat_id, Group.title)
                    .order_by(func.count(RequestLog.id).desc())
                    .limit(limit)
                )
            ).all()

            if req_rows:
                return [
                    {
                        "chat_id": int(r.chat_id),
                        "title": r.title or "گروه بدون نام",
                        "requests": int(r.requests),
                        "successful": int(r.successful),
                        "messages": int(r.requests),
                    }
                    for r in req_rows
                ]

            # 2. Fallback to Message table for groups only (chat_id < 0)
            msg_rows = (
                await session.execute(
                    select(
                        Message.chat_id,
                        Group.title,
                        func.count(Message.id).label("count"),
                    )
                    .outerjoin(Group, Group.telegram_chat_id == Message.chat_id)
                    .where(Message.chat_id < 0)
                    .group_by(Message.chat_id, Group.title)
                    .order_by(func.count(Message.id).desc())
                    .limit(limit)
                )
            ).all()
            return [
                {
                    "chat_id": int(r.chat_id),
                    "title": r.title or "گروه بدون نام",
                    "requests": int(r.count),
                    "successful": int(r.count),
                    "messages": int(r.count),
                }
                for r in msg_rows
            ]

    async def full_snapshot(self) -> dict[str, Any]:
        data = await self.snapshot()
        data["top_active_groups"] = await self.top_active_groups()
        return data
