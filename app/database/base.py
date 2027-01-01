"""Async SQLAlchemy engine/session infrastructure shared by the whole app."""

from __future__ import annotations

import logging
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import MetaData, event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

logger = logging.getLogger(__name__)

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    """Timezone-aware UTC now — the single time source for DB writes."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def to_utc_naive(value: datetime) -> datetime:
    """Normalize any datetime to naive UTC for storage."""
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _url_query(url: str) -> dict[str, str]:
    return dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))


def _with_query_params(url: str, params: dict[str, str]) -> str:
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update(params)
    return urlunsplit(parts._replace(query=urlencode(query)))


def _is_transaction_pooler_port(url: str) -> bool:
    """Supabase shared/dedicated pooler transaction mode listens on 6543."""
    try:
        return urlsplit(url).port == 6543
    except ValueError:
        return False


def make_async_engine(
    database_url: str,
    *,
    echo: bool = False,
    pool_size: int | None = None,
    max_overflow: int | None = None,
    pool_timeout: float | None = None,
    pool_recycle: int | None = None,
    pool_pre_ping: bool | None = None,
    statement_cache_size: int | None = None,
    ssl_mode: str | None = None,
    ssl_rootcert: str | None = None,
    **kwargs: Any,
) -> AsyncEngine:
    """Create the async engine with portable SQLite/PostgreSQL defaults.

    PostgreSQL (one long-running bot process): pool_size=3,
    max_overflow=2 (5 connections max), pool_timeout=30, pool_recycle=300,
    pool_pre_ping=True. Across N processes the total is N*5 app connections
    plus at most 1 transient for Alembic/tooling — keep N small and well
    under provider caps (Supabase Nano: 60 direct / 200 pooler clients).

    ``ssl_mode``: None (use URL/defaults), "disable", "require"
    (encrypt, no hostname verification — explicit opt-in only), or
    "verify-full" (encrypt + verify chain/hostname with system CA or
    ``ssl_rootcert``). Never silently downgrade: verify-full against a
    host that fails verification raises at connect time.

    Transaction pooling (port 6543) does not support prepared statements:
    when detected and no explicit cache size is configured, the asyncpg
    statement cache is forced to 0.
    """
    is_sqlite = database_url.startswith("sqlite")
    if is_sqlite:
        kwargs.setdefault("pool_pre_ping", False)
        connect_args = kwargs.setdefault("connect_args", {})
        connect_args.setdefault("timeout", 60.0)
    else:
        kwargs.setdefault("pool_pre_ping", True if pool_pre_ping is None else pool_pre_ping)
        kwargs.setdefault("pool_size", 3 if pool_size is None else pool_size)
        kwargs.setdefault("max_overflow", 2 if max_overflow is None else max_overflow)
        kwargs.setdefault("pool_timeout", 30.0 if pool_timeout is None else pool_timeout)
        kwargs.setdefault("pool_recycle", 300 if pool_recycle is None else pool_recycle)

        connect_args = dict(kwargs.get("connect_args") or {})
        query = _url_query(database_url)

        cache_size = statement_cache_size
        if cache_size is None:
            if "statement_cache_size" in query:
                cache_size = int(query["statement_cache_size"])
            elif _is_transaction_pooler_port(database_url):
                cache_size = 0
                logger.warning(
                    "transaction-mode pooler port 6543 detected; forcing "
                    "prepared statement cache off (statement_cache_size=0)"
                )
        if cache_size is not None:
            connect_args["statement_cache_size"] = cache_size
            # SQLAlchemy rejects a duplicate cache-size kwarg from the URL
            # query string when also present in connect_args, so normalize
            # the URL to a single source of truth.
            database_url = _with_query_params(
                database_url, {"statement_cache_size": str(cache_size)}
            )
            connect_args.pop("prepared_statement_cache_size", None)

        if ssl_mode is not None:
            mode = ssl_mode.strip().lower()
            if mode == "disable":
                connect_args["ssl"] = None
            elif mode == "require":
                context = ssl.create_default_context()
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
                connect_args["ssl"] = context
            elif mode == "verify-full":
                connect_args["ssl"] = ssl.create_default_context(cafile=ssl_rootcert)
            else:
                raise ValueError(
                    f"unsupported db_ssl_mode {ssl_mode!r} "
                    "(expected disable | require | verify-full)"
                )
        elif "ssl" not in connect_args and "sslmode" not in query and ssl_rootcert:
            connect_args["ssl"] = ssl.create_default_context(cafile=ssl_rootcert)
        if connect_args:
            kwargs["connect_args"] = connect_args
    engine = create_async_engine(database_url, echo=echo, **kwargs)

    if is_sqlite or engine.dialect.name == "sqlite":
        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            try:
                for pragma in (
                    "PRAGMA journal_mode=WAL",
                    "PRAGMA busy_timeout=60000",
                    "PRAGMA synchronous=NORMAL",
                    "PRAGMA foreign_keys=ON",
                ):
                    try:
                        cursor.execute(pragma)
                    except Exception:
                        pass
            finally:
                cursor.close()

    return engine


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


@asynccontextmanager
async def session_scope(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Transactional scope: commits on success, rolls back on error."""
    async with sessionmaker() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            try:
                await session.rollback()
            except Exception:
                pass
            raise
