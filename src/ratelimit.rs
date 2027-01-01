//! Per-user sliding-window rate limiter.
//!
//! Keyed by [`UserId`] (independent of the chat-keyed sessions), so each user
//! gets their own inbound message budget. Defaults to 10 messages / 60s and is
//! env-configurable via `RATE_LIMIT_PER_MIN`.
//!
//! Time is measured with a monotonic [`Instant`], not wall-clock time, so an
//! NTP/system-clock step cannot corrupt the window. Idle users are swept by
//! [`RateLimiter::cleanup`] (or its background task) so the map cannot grow
//! without bound for one-off users.

use std::collections::{HashMap, VecDeque};
use std::sync::Arc;
use std::time::{Duration, Instant};

use tokio::sync::RwLock;

use crate::session::UserId;

/// Sliding 60-second window counter. Cheap to clone (inner [`Arc`]).
#[derive(Clone)]
pub struct RateLimiter {
    windows: Arc<RwLock<HashMap<UserId, VecDeque<Instant>>>>,
    limit: usize,
    window: Duration,
}

impl RateLimiter {
    /// Create a limiter allowing `limit_per_minute` messages per 60s window.
    pub fn new(limit_per_minute: u32) -> Self {
        Self {
            windows: Arc::new(RwLock::new(HashMap::new())),
            // A limit of 0 would lock everyone out; clamp to at least 1.
            limit: limit_per_minute.max(1) as usize,
            window: Duration::from_secs(60),
        }
    }

    /// Record an attempt at monotonic time `now`. Returns `true` if allowed,
    /// `false` if the user is over the limit. Rejected attempts are not recorded.
    ///
    /// Taking an explicit timestamp makes the window logic deterministic in
    /// tests without sleeping.
    pub async fn check_at(&self, user: UserId, now: Instant) -> bool {
        let mut map = self.windows.write().await;
        let times = map.entry(user).or_default();

        // Drop timestamps that have aged out of the window. `front()` is the
        // oldest. If `now - window` cannot be represented (the monotonic epoch
        // is very recent), nothing can be older than the window, so skip
        // eviction rather than using a bogus cutoff.
        if let Some(cutoff) = now.checked_sub(self.window) {
            while times.front().is_some_and(|oldest| *oldest < cutoff) {
                times.pop_front();
            }
        }

        if times.len() >= self.limit {
            false
        } else {
            times.push_back(now);
            true
        }
    }

    /// Production check using the current monotonic time.
    pub async fn check(&self, user: UserId) -> bool {
        self.check_at(user, Instant::now()).await
    }

    /// Remove users whose whole window has expired (and empty entries).
    ///
    /// Returns the number of map entries removed. This bounds memory for users
    /// that send a few messages and never return; call it on a slow interval
    /// (see [`RateLimiter::spawn_cleanup_task`]).
    pub async fn cleanup(&self, now: Instant) -> usize {
        let Some(cutoff) = now.checked_sub(self.window) else {
            // Monotonic epoch is recent enough that the window predates it:
            // no entry can be fully expired yet.
            return 0;
        };

        let mut map = self.windows.write().await;
        let before = map.len();
        map.retain(|_user, times| {
            // Newest timestamp is at the back. Keep the entry only while at
            // least one timestamp remains inside the window.
            times.back().is_some_and(|newest| *newest >= cutoff)
        });
        before - map.len()
    }

    /// Spawn a background task that periodically sweeps expired/idle windows.
    ///
    /// The first (immediate) tick is consumed so nothing is swept at boot.
    pub fn spawn_cleanup_task(&self, interval: Duration) {
        let limiter = self.clone();
        tokio::spawn(async move {
            let mut ticker = tokio::time::interval(interval);
            let _ = ticker.tick().await;
            loop {
                let _ = ticker.tick().await;
                limiter.cleanup(Instant::now()).await;
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn sliding_window_allows_limit_then_rejects_and_recovers() {
        let limiter = RateLimiter::new(3);
        let user = UserId(1);
        let t0 = Instant::now();

        assert!(limiter.check_at(user, t0).await);
        assert!(limiter.check_at(user, t0 + Duration::from_secs(10)).await);
        assert!(limiter.check_at(user, t0 + Duration::from_secs(20)).await);

        // Fourth message within the same 60s window exceeds the limit.
        assert!(!limiter.check_at(user, t0 + Duration::from_secs(30)).await);

        // Another user has an independent budget.
        assert!(
            limiter
                .check_at(UserId(2), t0 + Duration::from_secs(30))
                .await
        );

        // Once the oldest timestamps slide out of the window, capacity returns.
        assert!(limiter.check_at(user, t0 + Duration::from_secs(61)).await);
    }

    #[tokio::test]
    async fn zero_limit_is_clamped_to_one() {
        let limiter = RateLimiter::new(0);
        let user = UserId(1);
        let now = Instant::now();
        assert!(limiter.check_at(user, now).await);
        assert!(!limiter.check_at(user, now + Duration::from_secs(1)).await);
    }

    #[tokio::test]
    async fn cleanup_removes_idle_users_but_keeps_recent() {
        let limiter = RateLimiter::new(5);
        let t0 = Instant::now();

        limiter.check_at(UserId(1), t0).await;
        limiter.check_at(UserId(2), t0).await;
        // User 3 is active later, so its window is still fresh at t0+61.
        limiter
            .check_at(UserId(3), t0 + Duration::from_secs(30))
            .await;

        // cutoff = t0+1s. Users 1 and 2 (newest = t0) are fully expired and
        // removed; user 3 (newest = t0+30) is retained.
        let removed = limiter.cleanup(t0 + Duration::from_secs(61)).await;
        assert_eq!(removed, 2, "two idle users swept, active user retained");

        // Idempotent: a second sweep at the same instant removes nothing.
        assert_eq!(limiter.cleanup(t0 + Duration::from_secs(61)).await, 0);
    }
}
