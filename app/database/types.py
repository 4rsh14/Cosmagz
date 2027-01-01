"""Custom SQLAlchemy column types."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, Dialect
from sqlalchemy.types import TypeDecorator

from app.database.base import to_utc_naive


class UTCDateTime(TypeDecorator[datetime]):
    """Store naive UTC datetimes; expose timezone-aware UTC datetimes.

    Works identically on SQLite (no tz support) and PostgreSQL (timestamptz
    not required — we normalize to UTC ourselves).
    """

    impl = DateTime
    cache_ok: bool = True

    @property
    def python_type(self) -> type[datetime]:
        return datetime

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return to_utc_naive(value)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

