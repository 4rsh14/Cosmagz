//! PostgreSQL persistence layer.
//!
//! This module is the only place SQL lives: [`repositories`] hold per-table
//! queries and [`service::PersistenceService`] is the application service that
//! orchestrates multi-step writes/transactions, session hydration and the
//! mapping from an LLM turn outcome to durable rows. Telegram handlers and the
//! LLM provider/runtime never write SQL.
//!
//! The database is the source of truth; [`crate::session::SessionStore`] remains
//! the bounded hot cache/active context. Live PostgreSQL verification is
//! `VERIFICATION_REQUIRED`/`BLOCKED` without a reachable `DATABASE_URL`; the
//! `#[ignore]` tests in `live_tests` are the real Postgres suite (they need
//! `TEST_DATABASE_URL`) and are not run by the offline gate.

pub mod models;
pub mod repositories;
pub mod service;

#[cfg(test)]
mod live_tests;

use std::error::Error;
use std::fmt;
use std::time::Duration;

use sqlx::migrate::Migrator;
use sqlx::postgres::{PgPool, PgPoolOptions};

pub use models::*;
pub use repositories::*;
pub use service::*;

/// Versioned migrations embedded at compile time from `../../migrations`.
///
/// `migrate!()` only reads and hashes the SQL files; it does **not** connect to a
/// database at compile time, so offline builds work without `DATABASE_URL`.
pub static MIGRATOR: Migrator = sqlx::migrate!("./migrations");

/// Structured database startup / runtime errors.
#[derive(Debug)]
pub enum DbError {
    /// Invalid configuration (e.g. unsupported URL scheme).
    Config(String),
    /// Connection, pool or query failure.
    Query(sqlx::Error),
    /// Migration execution failure.
    Migrate(sqlx::migrate::MigrateError),
}

impl fmt::Display for DbError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            DbError::Config(message) => {
                write!(f, "database configuration error: {message}")
            }
            DbError::Query(error) => write!(f, "database query/connection error: {error}"),
            DbError::Migrate(error) => write!(f, "database migration error: {error}"),
        }
    }
}

impl Error for DbError {
    fn source(&self) -> Option<&(dyn Error + 'static)> {
        match self {
            DbError::Query(error) => Some(error),
            DbError::Migrate(error) => Some(error),
            DbError::Config(_) => None,
        }
    }
}

impl From<sqlx::Error> for DbError {
    fn from(error: sqlx::Error) -> Self {
        DbError::Query(error)
    }
}

impl From<sqlx::migrate::MigrateError> for DbError {
    fn from(error: sqlx::migrate::MigrateError) -> Self {
        DbError::Migrate(error)
    }
}

/// A connected, migrated PostgreSQL handle.
///
/// The inner [`PgPool`] is cheap to clone (`Arc`-backed); clones share the same
/// connection pool.
#[derive(Clone)]
pub struct Database {
    pool: PgPool,
}

impl Database {
    /// Build a pool with explicit limits/timeouts, verify connectivity with a
    /// startup `SELECT 1`, then apply embedded migrations.
    pub async fn connect(
        url: &str,
        max_connections: u32,
        acquire_timeout: Duration,
    ) -> Result<Self, DbError> {
        let pool = PgPoolOptions::new()
            .max_connections(max_connections.max(1))
            .acquire_timeout(acquire_timeout)
            .connect(url)
            .await?;

        // Startup connection check: fail fast if the pool cannot reach the DB.
        sqlx::query("SELECT 1").execute(&pool).await?;

        // Versioned, checksummed migrations; each is applied in its own
        // transaction by the sqlx migrator and recorded in `_sqlx_migrations`.
        MIGRATOR.run(&pool).await?;

        Ok(Self { pool })
    }

    /// Shared connection pool.
    pub fn pool(&self) -> &PgPool {
        &self.pool
    }

    /// Live readiness probe (`SELECT 1`). Returns `false` if the pool cannot
    /// acquire/run a query; used by the background health task.
    pub async fn ping(&self) -> bool {
        sqlx::query("SELECT 1").execute(&self.pool).await.is_ok()
    }
}

#[cfg(test)]
mod tests {
    use super::MIGRATOR;

    #[test]
    fn embedded_migrations_are_versioned() {
        // migrate!() already proves the directory/files are found and named.
        assert!(
            MIGRATOR.migrations.len() >= 3,
            "expected initial + telegram inbox + runtime state migrations"
        );
        assert_eq!(MIGRATOR.migrations[0].version, 1);
        assert_eq!(MIGRATOR.migrations[1].version, 2);
        assert_eq!(MIGRATOR.migrations[2].version, 3);
    }

    #[test]
    fn init_sql_creates_required_schema() {
        let sql = include_str!("../../migrations/0001_init.sql");
        for required in [
            "CREATE TABLE IF NOT EXISTS users",
            "CREATE TABLE IF NOT EXISTS groups",
            "CREATE TABLE IF NOT EXISTS conversations",
            "CREATE TABLE IF NOT EXISTS messages",
            "CREATE TABLE IF NOT EXISTS usage_records",
            "TIMESTAMPTZ",
            "JSONB",
            "BIGINT",
            "uq_messages_external",
            "uq_messages_tool_call",
            "REFERENCES users(id)",
            "REFERENCES conversations(id)",
        ] {
            assert!(sql.contains(required), "migration missing: {required}");
        }
        let inbox = include_str!("../../migrations/0002_telegram_inbox.sql");
        for required in [
            "CREATE TABLE IF NOT EXISTS telegram_updates",
            "UNIQUE (platform, update_id)",
            "pending",
            "processing",
            "completed",
            "failed",
        ] {
            assert!(
                inbox.contains(required),
                "inbox migration missing: {required}"
            );
        }
        let state = include_str!("../../migrations/0003_telegram_runtime_state.sql");
        for required in [
            "CREATE TABLE IF NOT EXISTS telegram_poll_state",
            "telegram_outbox",
            "next_offset",
            "locked_at",
            "lease_expires_at",
        ] {
            assert!(
                state.contains(required),
                "runtime state migration missing: {required}"
            );
        }
    }
}
