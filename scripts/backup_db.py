"""Backup utility for the SQLite database in cosmagz.

Uses the SQLite online backup API (``Connection.backup()``) so a live WAL
database produces a consistent snapshot — a plain file copy of the main
.db misses recent commits still sitting in the -wal file.

Usage:
    python scripts/backup_db.py [--dest DIR] [--keep N]

Writes ``<dest>/cosmagz_<timestamp>.db`` plus a ``.meta.json`` sidecar
(size, sha256, integrity result). The copy is verified with
``PRAGMA integrity_check`` before success is reported.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config.settings import get_settings
from app.utils.storage import resolve_storage


async def _backup_async(src: Path, dest: Path) -> None:
    import aiosqlite

    async with aiosqlite.connect(str(src)) as source:
        async with aiosqlite.connect(str(dest)) as target:
            await source.backup(target)
            await target.commit()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _integrity_ok(path: Path) -> tuple[bool, str]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        result = str(row[0]) if row else "empty"
        return result == "ok", result
    finally:
        conn.close()


def _prune_old(backup_dir: Path, keep: int) -> None:
    if keep <= 0:
        return
    backups = sorted(backup_dir.glob("cosmagz_*.db"), key=lambda p: p.stat().st_mtime)
    for old in backups[:-keep] if len(backups) > keep else []:
        old.unlink(missing_ok=True)
        old.with_suffix(".db.meta.json").unlink(missing_ok=True)


async def main_async(args: argparse.Namespace) -> int:
    if getattr(args, "source", None):
        db_path = Path(args.source)
    else:
        settings = get_settings()
        layout = resolve_storage(settings)
        db_path = layout.effective_db_path
    if not db_path or not db_path.exists():
        print(f"[Backup] No database file found to backup at: {db_path}", file=sys.stderr)
        return 1

    backup_dir = Path(args.dest) if args.dest else Path("backups")
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = backup_dir / f"cosmagz_{timestamp}.db"

    await _backup_async(db_path, dest)
    ok, integrity = _integrity_ok(dest)
    if not ok:
        dest.unlink(missing_ok=True)
        print(f"[Backup] integrity check FAILED ({integrity}); backup discarded", file=sys.stderr)
        return 1

    meta = {
        "source": str(db_path),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "bytes": dest.stat().st_size,
        "sha256": _sha256(dest),
        "integrity_check": integrity,
        "method": "sqlite-online-backup-api",
    }
    meta_path = dest.with_suffix(".db.meta.json")
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    _prune_old(backup_dir, args.keep)
    print(f"[Backup] Database successfully backed up to: {dest}")
    print(f"[Backup] sha256={meta['sha256']} bytes={meta['bytes']}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Back up the cosmagz SQLite database.")
    parser.add_argument("--dest", default=None, help="Backup directory (default: ./backups)")
    parser.add_argument("--keep", type=int, default=7, help="Backups to retain (default: 7; 0 = keep all)")
    parser.add_argument("--source", default=None, help="Source SQLite file (default: from settings/storage)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(main_async(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
