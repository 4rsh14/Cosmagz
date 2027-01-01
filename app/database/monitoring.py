"""Database size monitoring for the 500 MB Supabase Free quota.

Reporting only: this module measures and warns; it never deletes.
Alerts must not trigger deletion (see docs/DATABASE_RETENTION_POLICY.md).

PostgreSQL: ``pg_database_size()`` is the quota-relevant number (data +
indexes). Physical disk usage (incl. WAL) is tracked separately via
``pg_ls_waldir()`` where available — the two quotas are different:
500 MB database-size quota vs 2 GB fixed Free disk (95% → read-only).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)

# (name, percent) warning thresholds against the configured DB limit.
WARN_THRESHOLDS: tuple[tuple[str, int], ...] = (
    ("warning_65", 65),
    ("critical_80", 80),
    ("critical_90", 90),
)


@dataclass
class TableSize:
    name: str
    total_bytes: int
    table_bytes: int | None = None
    index_bytes: int | None = None


@dataclass
class DatabaseSizeStatus:
    dialect: str
    database_bytes: int | None
    wal_bytes: int | None = None
    limit_bytes: int | None = None
    percent_of_limit: float | None = None
    largest_tables: list[TableSize] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "dialect": self.dialect,
            "database_bytes": self.database_bytes,
            "wal_bytes": self.wal_bytes,
            "limit_bytes": self.limit_bytes,
            "percent_of_limit": self.percent_of_limit,
            "largest_tables": [
                {
                    "name": t.name,
                    "total_bytes": t.total_bytes,
                    "table_bytes": t.table_bytes,
                    "index_bytes": t.index_bytes,
                }
                for t in self.largest_tables
            ],
            "warnings": list(self.warnings),
            "detail": self.detail,
        }


def _percent(used: int | None, limit: int | None) -> float | None:
    if used is None or limit is None or limit <= 0:
        return None
    return round(100.0 * used / limit, 2)


def _warnings_for(percent: float | None, limit_mb: int | None) -> list[str]:
    if percent is None:
        return []
    out: list[str] = []
    for name, threshold in WARN_THRESHOLDS:
        if percent >= threshold:
            out.append(
                f"database size is {percent:.1f}% of the {limit_mb} MB limit "
                f"({name}); investigate growth — no automatic deletion will occur"
            )
    return out


async def _postgres_status(engine: AsyncEngine, limit_mb: int | None) -> DatabaseSizeStatus:
    status = DatabaseSizeStatus(
        dialect="postgresql",
        database_bytes=None,
        limit_bytes=(limit_mb * 1024 * 1024 if limit_mb else None),
    )
    async with engine.connect() as conn:
        status.database_bytes = await conn.scalar(
            text("SELECT pg_database_size(current_database())")
        )
        try:
            status.wal_bytes = await conn.scalar(
                text("SELECT COALESCE(SUM(size), 0) FROM pg_ls_waldir()")
            )
        except Exception:  # noqa: BLE001 — WAL size is best-effort diagnostics
            status.wal_bytes = None
        rows = (
            await conn.execute(
                text(
                    """
                    SELECT relname AS name,
                           pg_total_relation_size(relid) AS total,
                           pg_relation_size(relid) AS tbl,
                           pg_indexes_size(relid) AS idx
                    FROM pg_catalog.pg_statio_user_tables
                    ORDER BY total DESC
                    LIMIT 10
                    """
                )
            )
        ).all()
        status.largest_tables = [
            TableSize(name=str(r[0]), total_bytes=int(r[1]), table_bytes=int(r[2]), index_bytes=int(r[3]))
            for r in rows
        ]
    status.percent_of_limit = _percent(status.database_bytes, status.limit_bytes)
    status.warnings = _warnings_for(status.percent_of_limit, limit_mb)
    status.detail = (
        f"database={status.database_bytes}B wal={status.wal_bytes}B "
        f"percent_of_limit={status.percent_of_limit}"
    )
    return status


async def _sqlite_status(engine: AsyncEngine, limit_mb: int | None) -> DatabaseSizeStatus:
    status = DatabaseSizeStatus(
        dialect="sqlite",
        database_bytes=None,
        limit_bytes=(limit_mb * 1024 * 1024 if limit_mb else None),
    )
    async with engine.connect() as conn:
        try:
            page_count = await conn.scalar(text("PRAGMA page_count"))
            page_size = await conn.scalar(text("PRAGMA page_size"))
            if page_count is not None and page_size:
                status.database_bytes = int(page_count) * int(page_size)
        except Exception:  # noqa: BLE001
            status.database_bytes = None
        try:
            rows = (
                await conn.execute(
                    text(
                        "SELECT name, SUM(pgsize) FROM dbstat GROUP BY name ORDER BY 2 DESC LIMIT 10"
                    )
                )
            ).all()
            status.largest_tables = [
                TableSize(name=str(r[0]), total_bytes=int(r[1] or 0)) for r in rows
            ]
        except Exception:  # noqa: BLE001 — dbstat may be unavailable in some builds
            status.largest_tables = []
    status.percent_of_limit = _percent(status.database_bytes, status.limit_bytes)
    status.warnings = _warnings_for(status.percent_of_limit, limit_mb)
    status.detail = f"sqlite database_bytes={status.database_bytes} (page_count*page_size)"
    return status


async def get_database_size_status(
    engine: AsyncEngine, *, limit_mb: int | None = 500
) -> DatabaseSizeStatus:
    """Measure database size (and largest tables) for quota monitoring."""
    if engine.dialect.name == "postgresql":
        return await _postgres_status(engine, limit_mb)
    return await _sqlite_status(engine, limit_mb)


def sqlite_file_size(database_url: str) -> int | None:
    """Physical SQLite file size (main file only), for local dev dashboards."""
    if not database_url.startswith("sqlite"):
        return None
    path = database_url.split(":///", 1)[-1] if ":///" in database_url else ""
    if not path or path == ":memory:":
        return None
    try:
        return Path(path).stat().st_size
    except OSError:
        return None


async def log_database_size_status(
    engine: AsyncEngine, *, limit_mb: int | None = 500
) -> DatabaseSizeStatus:
    """Measure and log size status; warnings are log lines only."""
    status = await get_database_size_status(engine, limit_mb=limit_mb)
    for warning in status.warnings:
        logger.warning("DB SIZE: %s", warning)
    logger.info(
        "database size status dialect=%s bytes=%s wal=%s percent_of_limit=%s",
        status.dialect,
        status.database_bytes,
        status.wal_bytes,
        status.percent_of_limit,
    )
    return status
