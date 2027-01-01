use anyhow::Result;
use serde_json::Value;
use sqlx::postgres::PgPool;
use sqlx::Row;

#[derive(Debug, Clone)]
pub struct ClaimedUpdate {
    pub update_id: i64,
    pub payload: Value,
    pub attempts: i32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ClaimDecision {
    Process,
    RetryLater,
    DeadLetter,
}

pub fn next_offset_from_batch(update_ids: &[i64]) -> Option<i64> {
    update_ids.iter().copied().max().map(|id| id + 1)
}

pub fn backoff_secs(attempts: i32) -> i64 {
    // 1,2,4,8,16,32,60...
    let exp = attempts.saturating_sub(1).clamp(0, 6) as u32;
    (1i64 << exp).min(60)
}

pub fn should_dead_letter(attempts: i32, max_attempts: i32) -> bool {
    attempts >= max_attempts.max(1)
}

#[derive(Clone)]
pub struct UpdateInbox {
    pool: PgPool,
}

impl UpdateInbox {
    pub fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    pub fn pool(&self) -> &PgPool {
        &self.pool
    }

    /// Process-level single poller guard (best-effort). Uses a session-level advisory lock.
    /// Returns true if lock acquired.
    pub async fn try_acquire_poller_lock(&self, key: i64) -> Result<bool> {
        let got = sqlx::query_scalar::<_, bool>("SELECT pg_try_advisory_lock($1)")
            .bind(key)
            .fetch_one(&self.pool)
            .await?;
        Ok(got)
    }

    pub async fn release_poller_lock(&self, key: i64) -> Result<()> {
        let _ = sqlx::query_scalar::<_, bool>("SELECT pg_advisory_unlock($1)")
            .bind(key)
            .fetch_one(&self.pool)
            .await?;
        Ok(())
    }

    /// Persist all updates and the next offset atomically.
    /// Returns number of newly inserted updates.
    pub async fn persist_batch_and_offset(
        &self,
        platform: &str,
        updates: &[(i64, Value)],
        next_offset: i64,
    ) -> Result<usize> {
        let mut tx = self.pool.begin().await?;
        let mut inserted = 0usize;
        for (update_id, payload) in updates {
            let row = sqlx::query(
                "INSERT INTO telegram_updates (platform, update_id, payload, status) \
                 VALUES ($1, $2, $3, 'pending') \
                 ON CONFLICT (platform, update_id) DO NOTHING",
            )
            .bind(platform)
            .bind(update_id)
            .bind(payload)
            .execute(&mut *tx)
            .await?;
            inserted += row.rows_affected() as usize;
        }
        sqlx::query(
            "INSERT INTO telegram_poll_state (platform, next_offset, updated_at) \
             VALUES ($1, $2, now()) \
             ON CONFLICT (platform) DO UPDATE SET next_offset=EXCLUDED.next_offset, updated_at=now()",
        )
        .bind(platform)
        .bind(next_offset)
        .execute(&mut *tx)
        .await?;
        tx.commit().await?;
        Ok(inserted)
    }

    pub async fn load_offset(&self, platform: &str) -> Result<Option<i64>> {
        let row = sqlx::query_scalar::<_, Option<i64>>(
            "SELECT next_offset FROM telegram_poll_state WHERE platform=$1",
        )
        .bind(platform)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.flatten())
    }

    /// Atomically claim one pending/retryable/expired-processing update.
    pub async fn claim_next(
        &self,
        platform: &str,
        lease_secs: i64,
        max_attempts: i32,
    ) -> Result<Option<ClaimedUpdate>> {
        let row = sqlx::query(
            "WITH cte AS (
                SELECT id FROM telegram_updates
                WHERE platform = $1
                  AND (
                        status = 'pending'
                        OR (status = 'processing' AND lease_expires_at IS NOT NULL AND lease_expires_at < now())
                        OR (status = 'failed' AND attempts < $4 AND (lease_expires_at IS NULL OR lease_expires_at < now()))
                      )
                ORDER BY update_id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            UPDATE telegram_updates u
            SET status = 'processing',
                locked_at = now(),
                lease_expires_at = now() + make_interval(secs => $2),
                attempts = u.attempts + 1,
                updated_at = now(),
                last_error = NULL
            FROM cte WHERE u.id = cte.id
            RETURNING u.update_id, u.payload, u.attempts",
        )
        .bind(platform)
        .bind(lease_secs)
        .bind(max_attempts)
        .bind(max_attempts)
        .fetch_optional(&self.pool)
        .await?;

        Ok(row.map(|r| ClaimedUpdate {
            update_id: r.get("update_id"),
            payload: r.get("payload"),
            attempts: r.get("attempts"),
        }))
    }

    pub async fn mark_completed(&self, platform: &str, update_id: i64) -> Result<()> {
        sqlx::query(
            "UPDATE telegram_updates SET status='completed', processed_at=now(), updated_at=now(), last_error=NULL, locked_at=NULL, lease_expires_at=NULL \
             WHERE platform=$1 AND update_id=$2",
        )
        .bind(platform)
        .bind(update_id)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    pub async fn mark_failed(
        &self,
        platform: &str,
        update_id: i64,
        attempts: i32,
        max_attempts: i32,
        error: &str,
    ) -> Result<ClaimDecision> {
        if should_dead_letter(attempts, max_attempts) {
            sqlx::query(
                "UPDATE telegram_updates SET status='failed', last_error=$3, updated_at=now(), locked_at=NULL, lease_expires_at=NULL \
                 WHERE platform=$1 AND update_id=$2",
            )
            .bind(platform)
            .bind(update_id)
            .bind(error)
            .execute(&self.pool)
            .await?;
            Ok(ClaimDecision::DeadLetter)
        } else {
            let delay = backoff_secs(attempts);
            sqlx::query(
                "UPDATE telegram_updates SET status='pending', last_error=$3, updated_at=now(), locked_at=NULL, lease_expires_at=now() + make_interval(secs => $4) \
                 WHERE platform=$1 AND update_id=$2",
            )
            .bind(platform)
            .bind(update_id)
            .bind(error)
            .bind(delay)
            .execute(&self.pool)
            .await?;
            Ok(ClaimDecision::RetryLater)
        }
    }

    /// For tests/observability.
    pub async fn status_of(&self, platform: &str, update_id: i64) -> Result<Option<String>> {
        let row = sqlx::query_scalar::<_, String>(
            "SELECT status FROM telegram_updates WHERE platform=$1 AND update_id=$2",
        )
        .bind(platform)
        .bind(update_id)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn next_offset_empty_batch() {
        assert_eq!(next_offset_from_batch(&[]), None);
    }

    #[test]
    fn next_offset_uses_max_plus_one() {
        assert_eq!(next_offset_from_batch(&[10, 12, 11]), Some(13));
    }

    #[test]
    fn backoff_caps() {
        assert_eq!(backoff_secs(1), 1);
        assert_eq!(backoff_secs(2), 2);
        assert_eq!(backoff_secs(3), 4);
        assert_eq!(backoff_secs(10), 60);
    }

    #[test]
    fn dead_letter_at_max() {
        assert!(!should_dead_letter(1, 5));
        assert!(!should_dead_letter(4, 5));
        assert!(should_dead_letter(5, 5));
        assert!(should_dead_letter(6, 5));
    }
}
