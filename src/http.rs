//! Process-wide shared HTTP client.
//!
//! Exactly one [`reqwest::Client`] is built at startup and shared via
//! [`crate::AppState`] for both LLM API calls and Telegram file downloads.
//! A [`reqwest::Client`] already wraps an connection pool internally, so
//! cloning it is cheap; constructing one per request would waste sockets and
//! defeat keep-alive.

use anyhow::Context;
use std::time::Duration;

/// Build the single shared client with the spec's pooling and keep-alive tuning.
pub fn shared_client() -> anyhow::Result<reqwest::Client> {
    reqwest::Client::builder()
        .pool_max_idle_per_host(8)
        .pool_idle_timeout(Duration::from_secs(90))
        .tcp_keepalive(Duration::from_secs(30))
        .http2_keep_alive_interval(Duration::from_secs(30))
        .timeout(Duration::from_secs(120))
        .build()
        .context("build shared reqwest client")
}
