"""Restore a PostgreSQL custom-format dump with pg_restore.

Safety rules:
- The target DATABASE is taken from --url / TARGET_DATABASE_URL, never
  from the dump itself.
- By default the target must be EMPTY (no user tables). Use --force only
  against a disposable database you intend to overwrite.
- pg_restore runs with --clean --if-exists --no-owner --exit-on-error so
  partial restores fail loudly instead of being reported as success.

Usage:
    python scripts/restore_postgres.py BACKUP.dump --url URL [--force]
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunsplit

import asyncpg


def _libpq_uri(url: str) -> str:
    parsed = urlparse(url)
    scheme = "postgresql" if parsed.scheme.startswith("postgresql+") else parsed.scheme
    query = {
        k: v
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k not in ("statement_cache_size", "prepared_statement_cache_size")
    }
    return urlunsplit((scheme, parsed.netloc, parsed.path, urlencode(query), ""))


def _asyncpg_kwargs(url: str) -> dict:
    parsed = urlparse(url)
    kwargs: dict = {"host": parsed.hostname or "localhost", "port": parsed.port or 5432}
    if parsed.username:
        kwargs["user"] = parsed.username
    if parsed.password:
        kwargs["password"] = parsed.password
    if parsed.path and parsed.path != "/":
        kwargs["database"] = parsed.path.lstrip("/")
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    if "host" in query:  # unix-socket style ?host=/path
        kwargs["host"] = query["host"]
    return kwargs


async def _target_table_count(url: str) -> int:
    conn = await asyncpg.connect(**_asyncpg_kwargs(url))
    try:
        row = await conn.fetchval(
            "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')"
        )
        return int(row or 0)
    finally:
        await conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Restore a PostgreSQL pg_dump custom archive.")
    parser.add_argument("backup", help="Path to cosmagz_pg_*.dump")
    parser.add_argument("--url", default=None, help="Target PostgreSQL URL (default: TARGET_DATABASE_URL or DATABASE_URL)")
    parser.add_argument("--pg-bin", default=None, help="Directory containing pg_restore")
    parser.add_argument("--force", action="store_true", help="Allow restoring into a non-empty target")
    args = parser.parse_args(argv)

    backup = Path(args.backup)
    if not backup.is_file() or backup.stat().st_size == 0:
        print(f"[Restore] backup not found or empty: {backup}", file=sys.stderr)
        return 2
    url = args.url or os.environ.get("TARGET_DATABASE_URL") or os.environ.get("DATABASE_URL", "")
    if not url.startswith(("postgresql", "postgres")):
        print("[Restore] target URL is not PostgreSQL", file=sys.stderr)
        return 2

    pg_restore = None
    if args.pg_bin:
        candidate = Path(args.pg_bin) / "pg_restore"
        if candidate.exists():
            pg_restore = str(candidate)
    if pg_restore is None:
        pg_restore = shutil.which("pg_restore")
    if not pg_restore:
        print("[Restore] pg_restore not found (install postgresql-client or pass --pg-bin)", file=sys.stderr)
        return 2

    import asyncio

    try:
        tables = asyncio.run(_target_table_count(url))
    except Exception as exc:  # noqa: BLE001
        print(f"[Restore] cannot inspect target database: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if tables > 0 and not args.force:
        print(
            f"[Restore] target already has {tables} table(s); refusing. "
            "Restore into an empty disposable database, or pass --force to overwrite.",
            file=sys.stderr,
        )
        return 2

    env = dict(os.environ)
    env["PGCONNECT_TIMEOUT"] = env.get("PGCONNECT_TIMEOUT", "30")
    cmd = [
        pg_restore,
        "--clean",
        "--if-exists",
        "--no-owner",
        "--no-privileges",
        "--exit-on-error",
        "--dbname=" + _libpq_uri(url),
        str(backup),
    ]
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=3600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"[Restore] pg_restore failed to run: {exc}", file=sys.stderr)
        return 1
    if proc.returncode != 0:
        print(f"[Restore] pg_restore exited {proc.returncode}:\n{(proc.stderr or '')[:3000]}", file=sys.stderr)
        return 1
    print(f"[Restore] restored {backup} into target database")
    return 0


if __name__ == "__main__":
    import asyncio  # noqa: F401  (kept for parity with _target_table_count helper)

    raise SystemExit(main())
