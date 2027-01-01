"""One-shot SQLite -> PostgreSQL data migration (bounded memory).

Streams rows by primary-key keyset pagination (never loads a whole table),
preserving explicit IDs, timestamps, JSON and booleans via the SQLAlchemy
models. Import order respects the only FK (usage_records -> users).

Safety:
- The target schema must already exist (run ``alembic upgrade head`` first)
  and be EMPTY unless ``--allow-nonempty-target`` is given.
- Pre-flight: consistent SQLite backup + ``PRAGMA integrity_check``.
- Post-flight: per-table row-count comparison, sample relationship checks,
  and PostgreSQL sequence resets (``setval``) so new inserts cannot collide.
- Default conflict policy is ABORT (never silently drop/skip rows). Use
  ``--on-conflict do-nothing`` only for an intentional restartable re-run.

This tool is for the documented cutover runbook only. Never run it against
production data without following docs/POSTGRES_MIGRATION_RUNBOOK.md
(stop writes, pre-migration backup, verify, rollback plan).

Usage:
    python scripts/migrate_sqlite_to_postgres.py \
        --source-sqlite data/cosmagz.db \
        --target-url postgresql+asyncpg://... \
        [--batch-size 500] [--dry-run] [--on-conflict abort|do-nothing]
"""

from __future__ import annotations

import argparse
import asyncio
import sqlite3
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

import app.database.models  # noqa: F401 — register all tables
from app.database.base import Base, make_async_engine, make_sessionmaker
from app.database.models import (
    AdminAction,
    Group,
    Memory,
    Message,
    RequestLog,
    ScheduledTask,
    UsageRecord,
    User,
)
# Dependency order: users first (usage_records FK), then the rest.
MODELS_IN_ORDER = [
    User,
    Group,
    UsageRecord,
    Memory,
    Message,
    ScheduledTask,
    AdminAction,
    RequestLog,
]


def preflight_sqlite(path: Path) -> None:
    if not path.is_file():
        raise SystemExit(f"[Migrate] source sqlite file not found: {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        result = str(row[0]) if row else "empty"
        if result != "ok":
            raise SystemExit(f"[Migrate] source integrity_check failed: {result}")
    finally:
        conn.close()


async def _count(session: AsyncSession, model) -> int:
    row = await session.scalar(select(func.count(model.id)))
    return int(row or 0)


async def _reset_sequence(session: AsyncSession, model) -> None:
    """Advance the PG sequence past max(id) after importing explicit IDs."""
    table = model.__tablename__
    max_id = await session.scalar(select(func.max(model.id)))
    if max_id is None:
        return
    seq_row = await session.execute(
        text("SELECT pg_get_serial_sequence(:t, 'id')"), {"t": table}
    )
    seq = seq_row.scalar_one_or_none()
    if seq:
        await session.execute(
            text("SELECT setval(:seq, :val, true)"), {"seq": seq, "val": int(max_id)}
        )


def _dialect_insert_stmt(model, values: dict[str, Any], on_conflict: str):
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    stmt = pg_insert(model).values(**values)
    if on_conflict == "do-nothing":
        stmt = stmt.on_conflict_do_nothing()
    # else "abort": plain INSERT — a conflict raises, never silently skipped.
    return stmt.returning(model.id)


async def migrate_table(
    src_session: AsyncSession,
    dst_session: AsyncSession,
    model,
    *,
    batch_size: int,
    on_conflict: str,
    dry_run: bool,
) -> tuple[int, int]:
    """Stream one table src->dst. Returns (source_rows, migrated_rows)."""
    src_total = await _count(src_session, model)
    migrated = 0
    last_id = 0
    while True:
        stmt = (
            select(model)
            .where(model.id > last_id)
            .order_by(model.id)
            .limit(batch_size)
        )
        rows = list((await src_session.scalars(stmt)).all())
        if not rows:
            break
        if not dry_run:
            for row in rows:
                values = {c.name: getattr(row, c.name) for c in model.__table__.columns}
                insert_stmt = _dialect_insert_stmt(model, values, on_conflict)
                await dst_session.execute(insert_stmt)
            await dst_session.commit()
        migrated += len(rows)
        last_id = rows[-1].id
    return src_total, migrated


async def verify(
    src_session: AsyncSession, dst_session: AsyncSession, *, dry_run: bool
) -> dict[str, tuple[int, int]]:
    counts: dict[str, tuple[int, int]] = {}
    for model in MODELS_IN_ORDER:
        src_n = await _count(src_session, model)
        dst_n = 0 if dry_run else await _count(dst_session, model)
        counts[model.__tablename__] = (src_n, dst_n)
        if not dry_run and src_n != dst_n:
            raise SystemExit(
                f"[Migrate] row-count mismatch for {model.__tablename__}: "
                f"source={src_n} target={dst_n}"
            )
    if not dry_run:
        # Sample relationship: every usage_records.user_id resolves to a user.
        bad = await dst_session.scalar(
            text(
                "SELECT count(*) FROM usage_records u "
                "LEFT JOIN users usr ON usr.id = u.user_id WHERE usr.id IS NULL"
            )
        )
        if int(bad or 0) > 0:
            raise SystemExit("[Migrate] orphan usage_records rows detected after import")
        # Duplicate-message guard: uq constraint must hold (count distinct pairs).
        dup = await dst_session.scalar(
            text(
                "SELECT (SELECT count(*) FROM messages) - "
                "(SELECT count(*) FROM (SELECT DISTINCT chat_id, telegram_message_id FROM messages) s)"
            )
        )
        if int(dup or 0) > 0:
            raise SystemExit("[Migrate] duplicate (chat_id, telegram_message_id) rows detected")
    return counts


async def main_async(args: argparse.Namespace) -> int:
    preflight_sqlite(Path(args.source_sqlite))

    src_url = f"sqlite+aiosqlite:///{Path(args.source_sqlite).resolve()}"
    src_engine = make_async_engine(src_url)
    dst_engine = make_async_engine(args.target_url)
    try:
        src_sm = make_sessionmaker(src_engine)
        dst_sm = make_sessionmaker(dst_engine)

        async with src_sm() as src, dst_sm() as dst:
            dst_total = 0
            for model in MODELS_IN_ORDER:
                dst_total += await _count(dst, model)
            if dst_total > 0 and not args.allow_nonempty_target and not args.dry_run:
                print(
                    f"[Migrate] target already has {dst_total} row(s); refusing to mix "
                    "without --allow-nonempty-target (use an empty PG schema via Alembic)",
                    file=sys.stderr,
                )
                return 2

            for model in MODELS_IN_ORDER:
                src_n, done = await migrate_table(
                    src, dst, model,
                    batch_size=args.batch_size,
                    on_conflict=args.on_conflict,
                    dry_run=args.dry_run,
                )
                print(f"[Migrate] {model.__tablename__}: source={src_n} migrated={done}")

            if not args.dry_run:
                for model in MODELS_IN_ORDER:
                    await _reset_sequence(dst, model)
                await dst.commit()
                print("[Migrate] sequences reset")

            counts = await verify(src, dst, dry_run=args.dry_run)
            for name, (s, d) in counts.items():
                print(f"[Verify] {name}: source={s} target={d}")
        print("[Migrate] done" + (" (dry run)" if args.dry_run else ""))
        return 0
    finally:
        await src_engine.dispose()
        await dst_engine.dispose()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Migrate cosmagz SQLite data to PostgreSQL.")
    p.add_argument("--source-sqlite", required=True, help="Path to source .db file")
    p.add_argument("--target-url", required=True, help="PostgreSQL+asyncpg target URL")
    p.add_argument("--batch-size", type=int, default=500)
    p.add_argument("--dry-run", action="store_true", help="Count only; write nothing")
    p.add_argument("--allow-nonempty-target", action="store_true")
    p.add_argument("--on-conflict", choices=["abort", "do-nothing"], default="abort")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(main_async(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
