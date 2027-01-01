"""Unit tests for storage resolver module (app.utils.storage)."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config.settings import Settings
from app.exceptions import ConfigurationError
from app.utils.storage import (
    SQLITE_SCHEMES,
    StorageLayout,
    _is_relative_sqlite,
    _sqlite_path,
    can_create_files,
    fallback_base,
    resolve_storage,
)


def _make_settings(
    storage_mode: str = "auto",
    database_url: str = "sqlite+aiosqlite:///./data/cosmagz.db",
    log_dir: str | Path = "logs",
) -> SimpleNamespace:
    """Lightweight settings object for storage resolver tests."""
    return SimpleNamespace(
        storage_mode=storage_mode,
        database_url=database_url,
        log_dir=Path(log_dir) if isinstance(log_dir, str) else log_dir,
    )


def test_can_create_files_writable_directory(tmp_path: Path):
    target = tmp_path / "writable_dir"
    assert can_create_files(target) is True
    # Verify probe file was unlinked and directory was created
    assert target.exists()
    assert not list(target.glob(".write_probe_*"))


def test_can_create_files_non_writable(monkeypatch, tmp_path: Path):
    def fake_open(*args, **kwargs):
        raise OSError("Permission denied / sync lock")

    monkeypatch.setattr("builtins.open", fake_open)
    target = tmp_path / "protected_dir"
    assert can_create_files(target) is False


def test_is_relative_sqlite(tmp_path: Path):
    abs_posix = "/var/data/cosmagz.db"
    abs_win = (tmp_path / "data.db").resolve().as_posix()
    assert _is_relative_sqlite("sqlite+aiosqlite:///./data/cosmagz.db") is True
    assert _is_relative_sqlite("sqlite:///data/test.db") is True
    assert _is_relative_sqlite("sqlite+aiosqlite:///data/test.db") is True
    assert _is_relative_sqlite(f"sqlite+aiosqlite:///{abs_posix}") is False
    assert _is_relative_sqlite(f"sqlite+aiosqlite:///{abs_win}") is False
    assert _is_relative_sqlite("postgresql+asyncpg://user:pass@localhost/db") is False
    assert _is_relative_sqlite("sqlite+aiosqlite://") is False
    assert _is_relative_sqlite("sqlite://") is False
    assert _is_relative_sqlite("mysql://user:pass@localhost/db") is False


def test_sqlite_path():
    assert _sqlite_path("sqlite+aiosqlite:///./data/cosmagz.db") == Path("./data/cosmagz.db")
    assert _sqlite_path("sqlite:///relative/path.db") == Path("relative/path.db")


def test_fallback_base_with_localappdata(monkeypatch, tmp_path: Path):
    custom_appdata = str(tmp_path / "AppData" / "Local")
    monkeypatch.setenv("LOCALAPPDATA", custom_appdata)
    expected = Path(custom_appdata) / "cosmagz_bot_runtime"
    assert fallback_base() == expected


def test_fallback_base_without_localappdata(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    expected = tmp_path / "home" / ".local" / "share" / "cosmagz_bot"
    assert fallback_base() == expected


def test_storage_mode_auto_writable_uses_project_paths(tmp_path: Path):
    root = tmp_path / "project_root"
    root.mkdir(parents=True, exist_ok=True)
    settings = _make_settings(storage_mode="auto", database_url="sqlite+aiosqlite:///./data/cosmagz.db", log_dir="logs")

    layout = resolve_storage(settings, project_root=root, probe=lambda p: True)

    expected_db_path = (root / "data" / "cosmagz.db").as_posix()
    assert layout.degraded is False
    assert layout.reason == ""
    assert layout.db_url == f"sqlite+aiosqlite:///{expected_db_path}"
    assert layout.log_dir == root / "logs"
    assert layout.effective_db_path == Path(expected_db_path)


def test_storage_mode_auto_not_writable_falls_back(monkeypatch, tmp_path: Path):
    root = tmp_path / "project_root"
    fallback_root = tmp_path / "AppData" / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(fallback_root))

    settings = _make_settings(storage_mode="auto", database_url="sqlite+aiosqlite:///./data/cosmagz.db", log_dir="logs")

    layout = resolve_storage(settings, project_root=root, probe=lambda p: False)

    base = fallback_root / "cosmagz_bot_runtime"
    expected_db_path = (base / "data" / "cosmagz.db").as_posix()
    expected_log_dir = base / "logs"

    assert layout.degraded is True
    assert "OneDrive" in layout.reason or "cannot create/write" in layout.reason
    assert layout.db_url == f"sqlite+aiosqlite:///{expected_db_path}"
    assert layout.log_dir == expected_log_dir
    assert layout.effective_db_path == Path(expected_db_path)


def test_storage_mode_strict_writable_uses_project_paths(tmp_path: Path):
    root = tmp_path / "project_root"
    settings = _make_settings(storage_mode="strict", database_url="sqlite+aiosqlite:///./data/cosmagz.db", log_dir="logs")

    layout = resolve_storage(settings, project_root=root, probe=lambda p: True)

    expected_db_path = (root / "data" / "cosmagz.db").as_posix()
    assert layout.degraded is False
    assert layout.db_url == f"sqlite+aiosqlite:///{expected_db_path}"
    assert layout.log_dir == root / "logs"


def test_storage_mode_strict_not_writable_raises_configuration_error(tmp_path: Path):
    root = tmp_path / "project_root"
    settings = _make_settings(storage_mode="strict", database_url="sqlite+aiosqlite:///./data/cosmagz.db", log_dir="logs")

    with pytest.raises(ConfigurationError) as exc_info:
        resolve_storage(settings, project_root=root, probe=lambda p: False)

    assert "STORAGE_MODE=strict forbids falling back" in str(exc_info.value)


def test_storage_mode_force_project_uses_project_paths_even_when_not_writable(tmp_path: Path):
    root = tmp_path / "project_root"
    settings = _make_settings(
        storage_mode="force_project",
        database_url="sqlite+aiosqlite:///./data/cosmagz.db",
        log_dir="logs",
    )

    layout = resolve_storage(settings, project_root=root, probe=lambda p: False)

    expected_db_path = (root / "data" / "cosmagz.db").as_posix()
    assert layout.degraded is False
    assert layout.reason == ""
    assert layout.db_url == f"sqlite+aiosqlite:///{expected_db_path}"
    assert layout.log_dir == root / "logs"
    assert layout.effective_db_path == Path(expected_db_path)


def test_database_url_absolute_path_honored_verbatim(tmp_path: Path):
    root = tmp_path / "project_root"
    abs_db_file = (tmp_path / "custom_location" / "custom.db").resolve()
    abs_db_url = f"sqlite+aiosqlite:///{abs_db_file.as_posix()}"
    settings = _make_settings(
        storage_mode="auto",
        database_url=abs_db_url,
        log_dir="logs",
    )

    # Absolute DB is not relative, so db_url is preserved verbatim.
    # Relative log_dir falls back when probe fails.
    layout = resolve_storage(settings, project_root=root, probe=lambda p: False)

    assert layout.degraded is True
    assert layout.db_url == abs_db_url
    assert layout.effective_db_path == Path(abs_db_file.as_posix())


def test_database_url_absolute_path_when_writable(tmp_path: Path):
    root = tmp_path / "project_root"
    abs_db_file = (tmp_path / "custom_location" / "custom.db").resolve()
    abs_db_url = f"sqlite+aiosqlite:///{abs_db_file.as_posix()}"
    settings = _make_settings(
        storage_mode="auto",
        database_url=abs_db_url,
        log_dir="logs",
    )

    layout = resolve_storage(settings, project_root=root, probe=lambda p: True)

    assert layout.degraded is False
    assert layout.db_url == abs_db_url
    assert layout.log_dir == root / "logs"
    assert layout.effective_db_path == Path(abs_db_file.as_posix())


def test_log_dir_absolute_path_honored_verbatim(tmp_path: Path):
    root = tmp_path / "project_root"
    abs_logs = (tmp_path / "custom_logs").resolve()
    settings = _make_settings(
        storage_mode="auto",
        database_url="sqlite+aiosqlite:///./data/cosmagz.db",
        log_dir=abs_logs,
    )

    # When probe returns False, relative DB falls back, absolute log_dir stays verbatim.
    layout = resolve_storage(settings, project_root=root, probe=lambda p: False)

    assert layout.degraded is True
    assert layout.log_dir == abs_logs


def test_log_dir_absolute_path_when_writable(tmp_path: Path):
    root = tmp_path / "project_root"
    abs_logs = (tmp_path / "custom_logs").resolve()
    settings = _make_settings(
        storage_mode="auto",
        database_url="sqlite+aiosqlite:///./data/cosmagz.db",
        log_dir=abs_logs,
    )

    layout = resolve_storage(settings, project_root=root, probe=lambda p: True)

    expected_db_path = (root / "data" / "cosmagz.db").as_posix()
    assert layout.degraded is False
    assert layout.db_url == f"sqlite+aiosqlite:///{expected_db_path}"
    assert layout.log_dir == abs_logs


def test_both_database_and_log_dir_absolute_skips_probe(tmp_path: Path):
    root = tmp_path / "project_root"
    abs_db_file = (tmp_path / "var" / "lib" / "cosmagz" / "cosmagz.db").resolve()
    abs_db_url = f"sqlite+aiosqlite:///{abs_db_file.as_posix()}"
    abs_logs = (tmp_path / "var" / "log" / "cosmagz").resolve()
    settings = _make_settings(
        storage_mode="strict",
        database_url=abs_db_url,
        log_dir=abs_logs,
    )

    probe_called = False

    def probe_fn(p):
        nonlocal probe_called
        probe_called = True
        return False

    layout = resolve_storage(settings, project_root=root, probe=probe_fn)

    assert probe_called is False
    assert layout.degraded is False
    assert layout.db_url == abs_db_url
    assert layout.log_dir == abs_logs


def test_fallback_directory_creation_and_layout(monkeypatch, tmp_path: Path):
    root = tmp_path / "project_root"
    fake_appdata = tmp_path / "localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_appdata))

    settings = _make_settings(
        storage_mode="auto",
        database_url="sqlite+aiosqlite:///./data/custom_name.db",
        log_dir="my_logs",
    )

    layout = resolve_storage(settings, project_root=root, probe=lambda p: False)

    expected_base = fake_appdata / "cosmagz_bot_runtime"
    expected_db_path = expected_base / "data" / "custom_name.db"
    expected_log_dir = expected_base / "logs"

    assert layout.degraded is True
    assert layout.db_url == f"sqlite+aiosqlite:///{expected_db_path.as_posix()}"
    assert layout.log_dir == expected_log_dir
    assert layout.effective_db_path == expected_db_path


def test_db_url_format_sqlite_aiosqlite_both_modes(tmp_path: Path):
    root = tmp_path / "project_root"

    # 1. Project mode (writable)
    settings_proj = _make_settings(database_url="sqlite:///data/test.db", log_dir="logs")
    layout_proj = resolve_storage(settings_proj, project_root=root, probe=lambda p: True)
    assert layout_proj.db_url.startswith("sqlite+aiosqlite:///")

    # 2. Fallback mode (not writable)
    settings_fallback = _make_settings(database_url="sqlite:///data/test.db", log_dir="logs")
    layout_fallback = resolve_storage(settings_fallback, project_root=root, probe=lambda p: False)
    assert layout_fallback.db_url.startswith("sqlite+aiosqlite:///")


def test_non_sqlite_url_leaves_effective_db_path_none(tmp_path: Path):
    root = tmp_path / "project_root"
    pg_url = "postgresql+asyncpg://user:pass@localhost:5432/dbname"
    settings = _make_settings(database_url=pg_url, log_dir="logs")

    # Writable project
    layout_writable = resolve_storage(settings, project_root=root, probe=lambda p: True)
    assert layout_writable.db_url == pg_url
    assert layout_writable.effective_db_path is None

    # Degraded/fallback mode (log_dir falls back)
    layout_fallback = resolve_storage(settings, project_root=root, probe=lambda p: False)
    assert layout_fallback.db_url == pg_url
    assert layout_fallback.effective_db_path is None


def test_default_project_root_resolution():
    # When project_root is not supplied, it defaults to Path(__file__).resolve().parents[2]
    settings = _make_settings(storage_mode="auto", database_url="sqlite+aiosqlite:///./data/cosmagz.db", log_dir="logs")
    layout = resolve_storage(settings, probe=lambda p: True)

    from app.utils.storage import __file__ as storage_file_path

    expected_root = Path(storage_file_path).resolve().parents[2]
    assert layout.log_dir == expected_root / "logs"
    assert layout.db_url == f"sqlite+aiosqlite:///{(expected_root / 'data' / 'cosmagz.db').as_posix()}"


def test_settings_integration(settings: Settings, tmp_path: Path):
    # Tests resolution using real Settings fixture
    settings.storage_mode = "auto"
    settings.database_url = "sqlite+aiosqlite:///./data/cosmagz.db"
    settings.log_dir = Path("logs")

    layout = resolve_storage(settings, project_root=tmp_path, probe=lambda p: True)
    assert layout.degraded is False
    assert layout.log_dir == tmp_path / "logs"