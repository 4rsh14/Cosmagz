"""Retention service: bounded, configured cleanup for storage control.

Policies (see docs/DATABASE_RETENTION_POLICY.md):
- messages: latest-N-per-chat (existing behaviour, now using the configured
  keep count instead of a hard-coded fallback).
- request_logs: age-based, bounded batches (default 14 days, 7-30 allowed).
- scheduled_tasks: old completed/cancelled only (default 90 days).
- users/groups/memories(active)/admin_actions/usage_records: never deleted
  by retention. Alerts never trigger deletion.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database.base import session_scope, utcnow
from app.database.repositories.bundle import Repositories
from app.utils.logging_setup import get_logger

logger = get_logger("app.services.retention")

# Hard safety cap per run so a backlog cannot turn into one huge transaction.
_MAX_BATCHES_PER_RUN = 20


class RetentionService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        *,
        keep_recent_messages: int = 150,
        request_log_retention_days: int = 14,
        scheduled_task_retention_days: int = 90,
        batch_size: int = 500,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._keep_recent_messages = keep_recent_messages
        self._request_log_days = request_log_retention_days
        self._scheduled_task_days = scheduled_task_retention_days
        self._batch_size = batch_size

    async def run_once(self, *, max_batches: int = _MAX_BATCHES_PER_RUN) -> dict[str, int]:
        """Run one bounded retention pass. Returns rows deleted per table."""
        now = utcnow()
        result: dict[str, int] = {
            "messages": 0,
            "request_logs": 0,
            "scheduled_tasks": 0,
            "web_sessions": 0,
        }

        # Messages: latest-N-per-chat (existing semantics).
        try:
            async with session_scope(self._sessionmaker) as session:
                repos = Repositories(session)
                result["messages"] = await repos.messages.prune_all_chats(
                    self._keep_recent_messages
                )
        except Exception:  # noqa: BLE001 — one category must not block the rest
            logger.exception("retention: message pruning failed")

        # Request logs: age-based, bounded batches.
        cutoff = now - timedelta(days=self._request_log_days)
        try:
            for _ in range(max_batches):
                async with session_scope(self._sessionmaker) as session:
                    repos = Repositories(session)
                    deleted = await repos.request_logs.prune_older_than(
                        cutoff, batch_size=self._batch_size
                    )
                result["request_logs"] += deleted
                if deleted < self._batch_size:
                    break
        except Exception:  # noqa: BLE001
            logger.exception("retention: request_log pruning failed")

        # Scheduled tasks: terminal states only, bounded batches.
        task_cutoff = now - timedelta(days=self._scheduled_task_days)
        try:
            for _ in range(max_batches):
                async with session_scope(self._sessionmaker) as session:
                    repos = Repositories(session)
                    deleted = await repos.scheduled_tasks.prune_terminal_older_than(
                        task_cutoff, batch_size=self._batch_size
                    )
                result["scheduled_tasks"] += deleted
                if deleted < self._batch_size:
                    break
        except Exception:  # noqa: BLE001
            logger.exception("retention: scheduled_task pruning failed")

        # Expired web sessions (already rejected on access; removed here).
        try:
            for _ in range(max_batches):
                async with session_scope(self._sessionmaker) as session:
                    repos = Repositories(session)
                    deleted = await repos.web_sessions.delete_expired(
                        now=now, batch_size=self._batch_size
                    )
                result["web_sessions"] += deleted
                if deleted < self._batch_size:
                    break
        except Exception:  # noqa: BLE001
            logger.exception("retention: web_session pruning failed")

        if any(result.values()):
            logger.info("retention run complete: %s", result)
        return result
