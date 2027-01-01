"""PostgreSQL compatibility tests (disposable local PG only).

Resolution order for the PG URL:
1. ``COSMAGZ_TEST_POSTGRES_URL`` env var (CI service container / docker exec).
2. ``pgserver`` pip package (bundled throwaway PG) if importable.
3. Otherwise the whole module SKIPS with an explicit reason — CI without
   PG still passes on SQLite; nothing here ever touches Supabase.

Covers: repositories end-to-end, duplicate messages, constraints, JSON,
UTCDateTime, BigInteger IDs, sequence reset, rollback/reconnect, scheduler
queries, pruning batches, size monitoring, engine shutdown, Group upsert
concurrency, and fresh Alembic migrations.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text

from app.database.base import Base, make_async_engine, make_sessionmaker, session_scope, utcnow
from app.database.models import Group, Message, RequestLog, ScheduledTask, UsageRecord, User
from app.database.monitoring import get_database_size_status
from app.database.repositories.bundle import Repositories
from app.services.retention import RetentionService

import app.database.models  # noqa: F401


def _resolve_pg_url() -> tuple[str | None, str]:
    env_url = os.environ.get("COSMAGZ_TEST_POSTGRES_URL", "").strip()
    if env_url:
        return env_url, "env"
    try:
        import pgserver  # noqa: F401
    except Exception:
        return None, "pgserver not installed and COSMAGZ_TEST_POSTGRES_URL unset"
    return "pgserver", "pgserver"


PG_URL_RAW, PG_SOURCE = _resolve_pg_url()
pytestmark = pytest.mark.skipif(
    PG_URL_RAW is None,
    reason=f"PostgreSQL tests skipped: {PG_SOURCE}",
)


@pytest_asyncio.fixture()
async def pg_database():
    """Create a disposable database and yield (admin_url, test_url, cleanup)."""
    import asyncpg

    pgserver_obj = None
    if PG_SOURCE == "pgserver":
        import pgserver
        import tempfile

        data_dir = tempfile.mkdtemp(prefix="cosmagz_pg_test_")
        pgserver_obj = pgserver.get_server(data_dir)
        base_url = pgserver_obj.get_uri().replace("postgresql://", "postgresql+asyncpg://", 1)
        # pgserver URI uses ?host=<dir> socket form; normalize to asyncpg kwargs form.
        admin_url = base_url
        db_name = f"cosmagz_t_{uuid.uuid4().hex[:10]}"
        # pgserver default db is 'postgres'; create our test db via asyncpg.
        from urllib.parse import urlparse, parse_qs

        parsed = urlparse(base_url)
        host_q = parse_qs(parsed.query).get("host", [""])[0]
        conn = await asyncpg.connect(user="postgres", database="postgres", host=host_q or parsed.hostname or "localhost")
        try:
            await conn.execute(f'CREATE DATABASE "{db_name}"')
        finally:
            await conn.close()
        # URL form understood by sqlalchemy asyncpg dialect: ?host=<socketdir>
        test_url = base_url.rsplit("/", 1)[0] + f"/{db_name}"
        if host_q:
            test_url = base_url.split("?")[0].rsplit("/", 1)[0] + f"/{db_name}?host={host_q}"
        yield test_url
        # cleanup best-effort
        try:
            conn = await asyncpg.connect(user="postgres", database="postgres", host=host_q or "localhost")
            try:
                await conn.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
            finally:
                await conn.close()
        except Exception:
            pass
        try:
            pgserver_obj.cleanup()
        except Exception:
            pass
    else:
        # env URL: expect an admin connection to the maintenance db to create ours.
        from urllib.parse import urlparse

        admin_url = PG_URL_RAW  # type: ignore[assignment]
        parsed = urlparse(admin_url.replace("postgresql+asyncpg://", "postgresql://", 1))
        db_name = f"cosmagz_t_{uuid.uuid4().hex[:10]}"
        maint = dict(user=parsed.username or "postgres", database="postgres")
        if parsed.password:
            maint["password"] = parsed.password
        if parsed.hostname:
            maint["host"] = parsed.hostname
        if parsed.port:
            maint["port"] = parsed.port
        from urllib.parse import parse_qs

        host_q = parse_qs(parsed.query).get("host", [""])[0]
        if host_q:
            maint["host"] = host_q
        conn = await asyncpg.connect(**maint)
        try:
            await conn.execute(f'CREATE DATABASE "{db_name}"')
        finally:
            await conn.close()
        test_url = admin_url.rsplit("/", 1)[0] + f"/{db_name}"
        if "?" in admin_url:
            test_url = admin_url.split("?")[0].rsplit("/", 1)[0] + f"/{db_name}?{admin_url.split('?', 1)[1]}"
        yield test_url
        try:
            conn = await asyncpg.connect(**maint)
            try:
                await conn.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1", db_name
                )
                await conn.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
            finally:
                await conn.close()
        except Exception:
            pass


@pytest_asyncio.fixture()
async def pg_sessionmaker(pg_database):
    engine = make_async_engine(pg_database)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = make_sessionmaker(engine)
    try:
        yield sm
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_postgres_repositories_and_types(pg_sessionmaker):
    now = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
    async with session_scope(pg_sessionmaker) as session:
        repos = Repositories(session)
        user, created = await repos.users.get_or_create(777, username="pg", first_name="Pg")
        assert created is True
        assert user.telegram_user_id == 777

        group, g_created = await repos.groups.upsert(-100777, title="PG Group", type="supergroup")
        assert g_created is True
        group2, g_created2 = await repos.groups.upsert(-100777, title="PG Group Renamed")
        assert g_created2 is False
        assert group2.id == group.id
        assert group2.title == "PG Group Renamed"

        msg = await repos.messages.add(-100777, 1, telegram_user_id=777, text="hi pg", sent_at=now)
        assert msg is not None
        assert msg.sent_at == now  # UTCDateTime round-trip
        assert msg.sent_at.tzinfo == timezone.utc
        dup = await repos.messages.add(-100777, 1, text="dup")
        assert dup is None  # ON CONFLICT DO NOTHING via pg_insert branch

        assert await repos.usage.try_consume(user.id, "monthly", "2026-12", limit=5) is True
        assert await repos.usage.try_consume(user.id, "monthly", "2026-12", limit=1) is False
        await repos.usage.add_token_row(user.id, "monthly", "2026-12", 10, 5)
        rec = await repos.usage.get_usage(user.id, "monthly", "2026-12")
        assert rec is not None and rec.total_tokens == 15

        mem = await repos.memories.create("USER", 777, "pg memory", importance=0.7)
        assert mem.id is not None

        task = await repos.scheduled_tasks.create(
            telegram_user_id=777, chat_id=-100777, title="t", prompt="p",
            next_run_at=now - timedelta(minutes=1),
        )
        assert task.include_last_response is False  # boolean default on PG
        due = await repos.scheduled_tasks.get_due_tasks(now)
        assert any(t.id == task.id for t in due)

        log = await repos.request_logs.record("req-pg-1", user_telegram_id=777, success=True)
        log.created_at = now - timedelta(days=30)
        await session.flush()

        act = await repos.audit.record(1, "TEST", target_user_id=777, details={"k": "v"})
        assert act.details == {"k": "v"}  # JSON round-trip


@pytest.mark.asyncio
async def test_postgres_bigint_and_constraints(pg_sessionmaker):
    big = 9_876_543_210_123  # > 2^31, fits BigInteger only
    async with session_scope(pg_sessionmaker) as session:
        repos = Repositories(session)
        user, _ = await repos.users.get_or_create(big, username="big")
        assert user.telegram_user_id == big
    # Duplicate telegram id must violate the unique constraint (own txn —
    # nesting a second session_scope inside the first would deadlock the
    # small pool while the outer transaction holds its connection).
    with pytest.raises(Exception) as exc_info:
        async with session_scope(pg_sessionmaker) as s2:
            await Repositories(s2).users.create(big, username="dupe")
    msg = str(exc_info.value).lower()
    assert "unique" in msg or "duplicate" in msg


@pytest.mark.asyncio
async def test_postgres_concurrent_group_upsert(pg_sessionmaker):
    async def one_upsert(title: str):
        async with session_scope(pg_sessionmaker) as session:
            repos = Repositories(session)
            group, created = await repos.groups.upsert(-100888, title=title)
            return group.id, created

    results = await asyncio.gather(*[one_upsert(f"G{i}") for i in range(8)])
    ids = {gid for gid, _ in results}
    assert len(ids) == 1  # no race, single row
    async with pg_sessionmaker() as session:
        n = await session.scalar(select(func.count(Group.id)).where(Group.telegram_chat_id == -100888))
        assert int(n) == 1


@pytest.mark.asyncio
async def test_postgres_retention_batches(pg_sessionmaker):
    old = utcnow() - timedelta(days=30)
    async with session_scope(pg_sessionmaker) as session:
        repos = Repositories(session)
        for i in range(3):
            row = await repos.request_logs.record(f"r{i}", success=True)
            row.created_at = old
        await session.flush()
        deleted = await repos.request_logs.prune_older_than(utcnow() - timedelta(days=14), batch_size=2)
        assert deleted == 2
        deleted2 = await repos.request_logs.prune_older_than(utcnow() - timedelta(days=14), batch_size=500)
        assert deleted2 == 1

        task = await repos.scheduled_tasks.create(
            telegram_user_id=777, chat_id=-100777, title="old", prompt="p", next_run_at=old,
        )
        await repos.scheduled_tasks.update_status(task.id, "completed")
        task.updated_at = old
        await session.flush()
        pruned = await repos.scheduled_tasks.prune_terminal_older_than(utcnow() - timedelta(days=90), batch_size=500)
        assert pruned == 0  # 30d old < 90d retention
        pruned2 = await repos.scheduled_tasks.prune_terminal_older_than(utcnow() - timedelta(days=14), batch_size=500)
        assert pruned2 == 1

    svc = RetentionService(pg_sessionmaker, keep_recent_messages=5, request_log_retention_days=14,
                           scheduled_task_retention_days=90, batch_size=2)
    status = await svc.run_once()
    assert set(status) == {"messages", "request_logs", "scheduled_tasks", "web_sessions"}


@pytest.mark.asyncio
async def test_postgres_size_monitoring(pg_database):
    # Use a dedicated engine (as production log_database_size_status does):
    # borrowing a connection from another session/event-loop scope breaks
    # greenlet bridging on asyncpg.
    engine = make_async_engine(pg_database)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        status = await get_database_size_status(engine, limit_mb=500)
    finally:
        await engine.dispose()
    assert status.dialect == "postgresql"
    assert status.database_bytes is not None and status.database_bytes > 0
    assert status.percent_of_limit is not None
    assert any(t.name == "messages" for t in status.largest_tables)


@pytest.mark.asyncio
async def test_postgres_rollback_and_reconnect(pg_sessionmaker):
    with pytest.raises(RuntimeError):
        async with session_scope(pg_sessionmaker) as session:
            repos = Repositories(session)
            await repos.users.create(555_001, username="rollback")
            raise RuntimeError("boom")
    async with pg_sessionmaker() as session:
        assert await Repositories(session).users.get_by_telegram_id(555_001) is None
        # reconnect after failed txn: a fresh write works
        async with session_scope(pg_sessionmaker) as s2:
            user, created = await Repositories(s2).users.get_or_create(555_002, username="after")
            assert created is True


@pytest.mark.asyncio
async def test_postgres_sequence_reset_and_engine_shutdown(pg_database, tmp_path: Path):
    """Import explicit IDs, reset sequences, then insert without collision."""
    src_engine = make_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'seq_src.db'}")
    async with src_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    src_sm = make_sessionmaker(src_engine)
    async with session_scope(src_sm) as session:
        u = User(id=424242, telegram_user_id=424242, username="seq")
        session.add(u)
        await session.flush()

    dst_engine = make_async_engine(pg_database)
    async with dst_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    dst_sm = make_sessionmaker(dst_engine)
    try:
        async with session_scope(dst_sm) as session:
            session.add(User(id=424242, telegram_user_id=424242, username="seq"))
            await session.flush()
            seq = await session.scalar(text("SELECT pg_get_serial_sequence('users', 'id')"))
            await session.execute(text("SELECT setval(:s, 424242, true)"), {"s": seq})
        async with session_scope(dst_sm) as session:
            u2 = User(telegram_user_id=424243, username="next")
            session.add(u2)
            await session.flush()
            assert u2.id == 424243
    finally:
        await dst_engine.dispose()
        await src_engine.dispose()


@pytest.mark.asyncio
async def test_postgres_fresh_alembic_migrations(pg_database):
    """Fresh `alembic upgrade head` on an empty PG database (subprocess)."""
    alembic = shutil.which("alembic") or str(Path(".venv/bin/alembic"))
    env = dict(os.environ)
    env["DATABASE_URL"] = pg_database
    proc = subprocess.run(
        [alembic, "upgrade", "head"], cwd=".", env=env, capture_output=True, text=True, timeout=180,
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    proc2 = subprocess.run(
        [alembic, "current"], cwd=".", env=env, capture_output=True, text=True, timeout=120,
    )
    assert proc2.returncode == 0, proc2.stderr[-2000:]
    assert "f3b4c5d6e7a8 (head)" in proc2.stdout


@pytest.mark.asyncio
async def test_postgres_backup_restore_roundtrip(pg_database, tmp_path: Path):
    """pg_dump -> drop schema -> pg_restore into empty db (pgserver bins)."""
    pg_bin = None
    try:
        import pgserver

        pkg_dir = Path(pgserver.__file__).resolve().parent
        candidate = pkg_dir / "pginstall" / "bin"
        if (candidate / "pg_dump").exists():
            pg_bin = str(candidate)
    except Exception:
        pg_bin = None
    env_url = os.environ.get("COSMAGZ_TEST_POSTGRES_URL", "")
    if not pg_bin and not env_url:
        pytest.skip("no pg_dump binaries available for backup/restore test")
    if not pg_bin:
        found = shutil.which("pg_dump")
        if not found:
            pytest.skip("pg_dump not on PATH and COSMAGZ_TEST_POSTGRES_URL given without binaries")
        pg_bin = str(Path(found).parent)

    engine = make_async_engine(pg_database)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = make_sessionmaker(engine)
    async with session_scope(sm) as session:
        user, _ = await Repositories(session).users.get_or_create(31337, username="bkp")
        assert user.telegram_user_id == 31337
    await engine.dispose()

    from scripts.backup_postgres import main as backup_main

    rc = backup_main(["--url", pg_database, "--dest", str(tmp_path / "bkp"), "--pg-bin", pg_bin, "--keep", "0"])
    assert rc == 0
    dumps = sorted((tmp_path / "bkp").glob("cosmagz_pg_*.dump"))
    assert len(dumps) == 1 and dumps[0].stat().st_size > 0

    # Wipe + recreate schema via restore into the same (now empty) database:
    engine = make_async_engine(pg_database)
    async with engine.begin() as conn:
        await conn.execute(text('DROP SCHEMA public CASCADE; CREATE SCHEMA public;'))
    await engine.dispose()

    from scripts.restore_postgres import main as restore_main

    rc = restore_main([str(dumps[0]), "--url", pg_database, "--pg-bin", pg_bin])
    assert rc == 0

    engine = make_async_engine(pg_database)
    try:
        sm = make_sessionmaker(engine)
        async with sm() as session:
            user = await Repositories(session).users.get_by_telegram_id(31337)
            assert user is not None and user.username == "bkp"
    finally:
        await engine.dispose()
