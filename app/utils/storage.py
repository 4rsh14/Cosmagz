"""Runtime storage resolution for portable deployments.

Portable default: everything lives INSIDE the project folder
(``<project>/data`` and ``<project>/logs``).

Some environments block Python from writing inside synced folders (e.g.
OneDrive's ransomware/sync filter revokes write handles). When detected,
behaviour is controlled by ``STORAGE_MODE``:

* ``auto``   (default) — fall back to the OS per-user app-data directory,
  log a prominent warning and notify the super admin.
* ``strict`` — refuse to start with a clear error instead of writing
  anywhere outside the project folder.

Absolute ``DATABASE_URL`` / ``LOG_DIR`` values provided by the operator are
always honoured exactly as given (no probing, no rewriting).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from app.exceptions import ConfigurationError

SQLITE_SCHEMES = ("sqlite", "sqlite+aiosqlite")


def can_create_files(directory: Path) -> bool:
    """Probe whether Python can create + delete a file inside ``directory``."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / f".write_probe_{os.getpid()}"
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("ok")
        probe.unlink()
        return True
    except OSError:
        return False


def _is_relative_sqlite(database_url: str) -> bool:
    if not database_url.startswith(SQLITE_SCHEMES):
        return False
    path = database_url.split(":///", 1)[-1] if ":///" in database_url else ""
    if not path or path.startswith("/"):
        return False
    drive = os.path.splitdrive(path)[0]
    return not drive


def _sqlite_path(database_url: str) -> Path:
    path = database_url.split(":///", 1)[-1]
    return Path(path)


def fallback_base() -> Path:
    """Per-user OS location that Python can always write to."""
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        return Path(local_app) / "cosmagz_bot_runtime"
    return Path.home() / ".local" / "share" / "cosmagz_bot"


@dataclass
class StorageLayout:
    db_url: str                      # effective DATABASE_URL to use
    log_dir: Path                    # effective LOG_DIR to use
    degraded: bool = False           # True = writing outside the project folder
    reason: str = ""                 # human-readable explanation
    project_db_path: Path | None = None
    effective_db_path: Path | None = None


def resolve_storage(
    settings,
    *,
    project_root: Path | None = None,
    probe: object = None,
) -> StorageLayout:
    """Resolve effective DB/log locations honouring portability rules.

    ``probe`` is injectable for tests (defaults to :func:`can_create_files`).
    """
    root = project_root or Path(__file__).resolve().parents[2]
    check = probe or can_create_files

    mode = getattr(settings, "storage_mode", "auto").lower()
    db_url = settings.database_url
    log_dir_setting = Path(settings.log_dir)

    # Anchor relative locations to the project root as absolute paths so the
    # bot behaves identically regardless of the process working directory.
    db_is_rel = _is_relative_sqlite(db_url)
    log_is_rel = not log_dir_setting.is_absolute()
    if db_is_rel:
        db_url = f"sqlite+aiosqlite:///{(root / _sqlite_path(db_url)).as_posix()}"
        log_dir_setting = (root / log_dir_setting) if log_is_rel else log_dir_setting
    elif log_is_rel:
        log_dir_setting = root / log_dir_setting

    if not db_is_rel and not log_is_rel:
        # Both locations operator-pinned — nothing to resolve.
        return StorageLayout(db_url=db_url, log_dir=log_dir_setting)

    project_writable = bool(check(root))
    if project_writable or mode == "force_project":
        # Ensure project-relative directories exist.
        if db_url.startswith(SQLITE_SCHEMES):
            _sqlite_path(db_url).parent.mkdir(parents=True, exist_ok=True)
        Path(log_dir_setting).mkdir(parents=True, exist_ok=True)
        return StorageLayout(
            db_url=db_url,
            log_dir=log_dir_setting,
            degraded=False,
            effective_db_path=_sqlite_path(db_url) if db_url.startswith(SQLITE_SCHEMES) else None,
        )

    reason = (
        "Python cannot create/write files inside the project folder "
        "(filesystem filter, e.g. OneDrive ransomware/sync protection)."
    )
    if mode == "strict":
        raise ConfigurationError(
            f"{reason} STORAGE_MODE=strict forbids falling back outside the "
            "project folder. Fix folder permissions or set STORAGE_MODE=auto."
        )

    base = fallback_base()
    if db_is_rel:
        new_db_path = base / "data" / _sqlite_path(settings.database_url).name
        db_url = f"sqlite+aiosqlite:///{new_db_path.as_posix()}"
    if log_is_rel:
        log_dir_setting = base / "logs"

    # Ensure fallback directories exist so SQLite can create the DB file.
    if db_url.startswith(SQLITE_SCHEMES):
        _sqlite_path(db_url).parent.mkdir(parents=True, exist_ok=True)
    Path(log_dir_setting).mkdir(parents=True, exist_ok=True)

    return StorageLayout(
        db_url=db_url,
        log_dir=log_dir_setting,
        degraded=True,
        reason=reason,
        effective_db_path=_sqlite_path(db_url) if db_url.startswith(SQLITE_SCHEMES) else None,
    )
