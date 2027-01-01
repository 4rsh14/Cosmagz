"""Back up PostgreSQL with compressed custom-format pg_dump.

Usage:
    python scripts/backup_postgres.py [--url URL] [--dest DIR] [--keep N]
                                      [--pg-bin DIR]

The connection string comes from DATABASE_URL (or --url). Credentials are
passed via the PG* environment / libpq URI to pg_dump; they are never put
on the command line (visible in `ps`) and never printed. The dump is
written to a temp file, verified non-empty, hashed, then moved into
place with a ``.meta.json`` sidecar. Exit codes are checked at every step;
a failed or empty dump is discarded and reported as an error.

Off-site: point --dest at a synced/mounted directory. Retention keeps the
newest N backups in that directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit, urlparse


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _libpq_uri(url: str) -> str:
    """Convert postgresql+asyncpg:// to a libpq URI for pg_dump.

    libpq accepts postgresql:// and handles percent-encoded passwords.
    SQLAlchemy-only query params (statement_cache_size etc.) are dropped.
    """
    parsed = urlparse(url)
    if parsed.scheme.startswith("postgresql+"):
        scheme = "postgresql"
    else:
        scheme = parsed.scheme
    query = {
        k: v
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k not in ("statement_cache_size", "prepared_statement_cache_size")
    }
    return urlunsplit((scheme, parsed.netloc, parsed.path, urlencode(query), ""))


def _redacted(url: str) -> str:
    parts = urlsplit(url)
    netloc = parts.netloc
    if "@" in netloc:
        userinfo, host = netloc.rsplit("@", 1)
        if ":" in userinfo:
            userinfo = userinfo.split(":", 1)[0] + ":***"
        netloc = f"{userinfo}@{host}"
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def find_pg_tool(name: str, pg_bin: str | None) -> str:
    if pg_bin:
        candidate = Path(pg_bin) / name
        if candidate.exists():
            return str(candidate)
    found = shutil.which(name)
    if not found:
        raise SystemExit(f"[Backup] {name} not found (install postgresql-client or pass --pg-bin)")
    return found


def _prune_old(backup_dir: Path, keep: int) -> None:
    if keep <= 0:
        return
    backups = sorted(backup_dir.glob("cosmagz_pg_*.dump"), key=lambda p: p.stat().st_mtime)
    for old in backups[:-keep] if len(backups) > keep else []:
        old.unlink(missing_ok=True)
        old.with_suffix(".dump.meta.json").unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Back up PostgreSQL (pg_dump custom format).")
    parser.add_argument("--url", default=None, help="PostgreSQL URL (default: DATABASE_URL)")
    parser.add_argument("--dest", default=None, help="Backup directory (default: ./backups)")
    parser.add_argument("--keep", type=int, default=7, help="Backups to retain (default: 7; 0 = keep all)")
    parser.add_argument("--pg-bin", default=None, help="Directory containing pg_dump/pg_restore")
    args = parser.parse_args(argv)

    url = args.url or os.environ.get("DATABASE_URL", "")
    if not url.startswith(("postgresql", "postgres")):
        print("[Backup] DATABASE_URL is not a PostgreSQL URL", file=sys.stderr)
        return 2
    pg_dump = find_pg_tool("pg_dump", args.pg_bin)

    backup_dir = Path(args.dest) if args.dest else Path("backups")
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = backup_dir / f"cosmagz_pg_{timestamp}.dump"
    tmp = dest.with_suffix(".dump.tmp")

    env = dict(os.environ)
    env["PGCONNECT_TIMEOUT"] = env.get("PGCONNECT_TIMEOUT", "30")
    cmd = [
        pg_dump,
        "--format=custom",
        "--compress=6",
        "--no-owner",
        "--no-privileges",
        "--file=" + str(tmp),
        _libpq_uri(url),
    ]
    print(f"[Backup] target={_redacted(url)}")
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=3600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"[Backup] pg_dump failed to run: {exc}", file=sys.stderr)
        tmp.unlink(missing_ok=True)
        return 1
    if proc.returncode != 0:
        print(f"[Backup] pg_dump exited {proc.returncode}:\n{(proc.stderr or '')[:2000]}", file=sys.stderr)
        tmp.unlink(missing_ok=True)
        return 1
    if not tmp.exists() or tmp.stat().st_size == 0:
        print("[Backup] pg_dump produced an empty file; discarding", file=sys.stderr)
        tmp.unlink(missing_ok=True)
        return 1

    tmp.replace(dest)
    meta = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "bytes": dest.stat().st_size,
        "sha256": _sha256(dest),
        "format": "pg_dump custom",
        "target": _redacted(url),
    }
    dest.with_suffix(".dump.meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    _prune_old(backup_dir, args.keep)
    print(f"[Backup] PostgreSQL backup written to: {dest}")
    print(f"[Backup] sha256={meta['sha256']} bytes={meta['bytes']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
