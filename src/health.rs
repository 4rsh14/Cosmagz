//! Minimal, dependency-free HTTP health/readiness server for Render / LBs.
//!
//! Binds `0.0.0.0:$PORT` on a small thread-per-connection loop (blocking
//! `std::net`, no extra async server dependency). Two distinct probes:
//!
//! - `GET /health` — **liveness**: the process is up. Returns 200 even when
//!   degraded so the platform supervisor can reach it; the JSON body reports
//!   exactly what is unconfigured/disconnected.
//! - `GET /ready` — **readiness**: 200 only when Telegram + DB are connected
//!   and config is complete; otherwise 503 with the same diagnostic body.
//!
//! Unknown paths return 404 and wrong methods return 405 with an `Allow`
//! header. Connections have read/write timeouts so an idle client cannot hold
//! a thread forever. No secret values are ever included — only env var names
//! and boolean status.

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::Duration;

use serde_json::{json, Value};

use crate::config::Config;

/// Live subsystem connectivity that readiness reflects.
///
/// Flags start `false`; the Telegram runtime and database pool set them to
/// `true` only after they have actually connected. They are never hardcoded to
/// `true`, so `/ready` cannot report a fake healthy state.
#[derive(Default)]
pub struct HealthState {
    telegram_connected: AtomicBool,
    db_connected: AtomicBool,
}

impl HealthState {
    pub fn set_telegram(&self, connected: bool) {
        self.telegram_connected.store(connected, Ordering::Relaxed);
    }

    pub fn set_db(&self, connected: bool) {
        self.db_connected.store(connected, Ordering::Relaxed);
    }

    pub fn telegram(&self) -> bool {
        self.telegram_connected.load(Ordering::Relaxed)
    }

    pub fn db(&self) -> bool {
        self.db_connected.load(Ordering::Relaxed)
    }
}

/// Returns true when an optional config string is unset, empty, or still a
/// placeholder value supplied for first boot.
fn is_placeholder(value: Option<&str>) -> bool {
    match value.map(str::trim) {
        Some(s) if !s.is_empty() => {
            let lower = s.to_ascii_lowercase();
            lower == "placeholder"
                || lower.contains("user:password")
                || lower.contains("://placeholder")
                || lower.contains("postgresql://placeholder")
        }
        _ => true,
    }
}

/// Required env keys that are missing or still placeholders.
pub fn missing_env(config: &Config) -> Vec<&'static str> {
    let mut missing = Vec::new();

    if is_placeholder(config.telegram_bot_token.as_deref()) {
        missing.push("TELEGRAM_BOT_TOKEN");
    }
    // After normalization, unset/empty/0/invalid owner id is `None` => missing.
    if config.owner_telegram_id.is_none() {
        missing.push("OWNER_TELEGRAM_ID");
    }
    if is_placeholder(config.llm_api_key.as_deref()) {
        missing.push("LLM_API_KEY");
    }
    if is_placeholder(Some(config.llm_model.as_str())) {
        missing.push("LLM_MODEL");
    }
    if is_placeholder(config.database_url.as_deref()) {
        missing.push("DATABASE_URL");
    }
    if is_placeholder(Some(config.llm_base_url.as_str())) {
        missing.push("LLM_BASE_URL");
    }

    missing
}

/// Whether the instance is fully ready to serve production traffic.
///
/// Requires live Telegram + DB connectivity, a configured LLM and owner, and
/// no missing/placeholder env. Liveness (`/health`) is intentionally separate
/// and stays 200 while degraded.
pub fn readiness(config: &Config, db_connected: bool, telegram_connected: bool) -> bool {
    let missing = missing_env(config);
    let llm_configured = !is_placeholder(config.llm_api_key.as_deref())
        && !is_placeholder(Some(config.llm_model.as_str()));
    let owner_configured = config.owner_telegram_id.is_some();

    telegram_connected && db_connected && llm_configured && owner_configured && missing.is_empty()
}

/// Build the health JSON body.
///
/// `db_connected` / `telegram_connected` reflect live subsystem state. Before
/// the sqlx pool and Telegram adapter connect they are honestly `false`; the
/// service is `degraded`, not `ok`.
pub fn body(config: &Config, db_connected: bool, telegram_connected: bool) -> String {
    let missing = missing_env(config);
    let llm_configured = !is_placeholder(config.llm_api_key.as_deref())
        && !is_placeholder(Some(config.llm_model.as_str()));
    let owner_configured = config.owner_telegram_id.is_some();

    let all_healthy = readiness(config, db_connected, telegram_connected);
    let status = if all_healthy { "ok" } else { "degraded" };

    let value: Value = json!({
        "status": status,
        "telegram_connected": telegram_connected,
        "db_connected": db_connected,
        "llm_configured": llm_configured,
        "owner_configured": owner_configured,
        "missing_env": missing,
        "version": env!("CARGO_PKG_VERSION"),
    });

    value.to_string()
}

/// A pure routing decision, free of network IO so it is unit-testable.
pub struct RouteResult {
    pub status: u16,
    pub reason: &'static str,
    pub body: String,
    pub allow: Option<&'static str>,
}

impl RouteResult {
    fn not_found() -> Self {
        Self {
            status: 404,
            reason: "Not Found",
            body: json!({ "error": "not found" }).to_string(),
            allow: None,
        }
    }

    fn method_not_allowed(allow: &'static str) -> Self {
        Self {
            status: 405,
            reason: "Method Not Allowed",
            body: json!({ "error": "method not allowed" }).to_string(),
            allow: Some(allow),
        }
    }

    /// Serialize to a raw HTTP/1.1 response. For HEAD requests the body bytes
    /// are omitted while `Content-Length` still describes the representation.
    fn to_http(&self, head: bool) -> String {
        let mut out = format!(
            "HTTP/1.1 {} {}\r\n\
             Content-Type: application/json; charset=utf-8\r\n\
             Content-Length: {}\r\n\
             Connection: close\r\n",
            self.status,
            self.reason,
            self.body.len()
        );
        if let Some(allow) = self.allow {
            out.push_str(&format!("Allow: {allow}\r\n"));
        }
        out.push_str("\r\n");
        if !head {
            out.push_str(&self.body);
        }
        out
    }
}

/// Route one parsed request. `method`/`raw_path` come from the request line.
pub fn route(method: &str, raw_path: &str, config: &Config, health: &HealthState) -> RouteResult {
    // Drop any query string for path matching.
    let path = raw_path.split('?').next().unwrap_or(raw_path);
    let is_get_or_head = method.eq_ignore_ascii_case("GET") || method.eq_ignore_ascii_case("HEAD");
    let known_path = matches!(path, "/health" | "/ready");

    // A known path reached with a non-GET/HEAD method is 405, regardless of case.
    if known_path && !is_get_or_head {
        return RouteResult::method_not_allowed("GET, HEAD");
    }

    let method_upper = method.to_ascii_uppercase();
    let db = health.db();
    let tg = health.telegram();

    match (method_upper.as_str(), path) {
        ("GET" | "HEAD", "/health") => {
            // Liveness: the process is up. Degraded is reported in the body but
            // the status is 200 so the platform health check still passes.
            RouteResult {
                status: 200,
                reason: "OK",
                body: body(config, db, tg),
                allow: None,
            }
        }
        ("GET" | "HEAD", "/ready") => {
            let ready = readiness(config, db, tg);
            let response_body = body(config, db, tg);
            if ready {
                RouteResult {
                    status: 200,
                    reason: "OK",
                    body: response_body,
                    allow: None,
                }
            } else {
                RouteResult {
                    status: 503,
                    reason: "Service Unavailable",
                    body: response_body,
                    allow: None,
                }
            }
        }
        // Unknown path (including the not-yet-implemented /metrics): 404, never
        // a misleading 200 health body.
        _ => RouteResult::not_found(),
    }
}

/// Spawn the health server. Bind/accept failures are logged but never panic the
/// process (the bot/runtime can still run; the platform reports the port issue).
///
/// Every request is routed against the live [`HealthState`] and [`Config`]; the
/// response is rendered per request rather than from a frozen startup string.
pub fn spawn(port: u16, config: Arc<Config>, health: Arc<HealthState>) {
    thread::spawn(move || {
        let listener = match TcpListener::bind(("0.0.0.0", port)) {
            Ok(listener) => listener,
            Err(error) => {
                tracing::error!(%error, port, "health server failed to bind");
                return;
            }
        };

        tracing::info!(port, "health server listening on 0.0.0.0");

        for incoming in listener.incoming() {
            let stream = match incoming {
                Ok(stream) => stream,
                Err(error) => {
                    tracing::warn!(%error, "health accept failed");
                    continue;
                }
            };

            let config = config.clone();
            let health = health.clone();
            thread::spawn(move || handle_connection(stream, config, health));
        }
    });
}

fn handle_connection(mut stream: TcpStream, config: Arc<Config>, health: Arc<HealthState>) {
    // Bound slow/idle clients so a connection that never completes a request
    // cannot hold a thread indefinitely.
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));

    let mut buffer = [0u8; 2048];
    let n = match stream.read(&mut buffer) {
        Ok(0) => return, // client closed before sending bytes
        Ok(n) => n,
        Err(_) => return, // timeout / reset: drop the connection
    };

    let request = String::from_utf8_lossy(&buffer[..n]);
    let request_line = request.lines().next().unwrap_or("");
    let mut parts = request_line.split_whitespace();
    let method = parts.next().unwrap_or("");
    let path = parts.next().unwrap_or("/");
    if method.is_empty() {
        return; // malformed request line
    }

    let result = route(method, path, &config, &health);
    let is_head = method.eq_ignore_ascii_case("HEAD");
    let response = result.to_http(is_head);

    let _ = stream.write_all(response.as_bytes());
    let _ = stream.flush();
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_config() -> Config {
        Config {
            telegram_bot_token: Some("123:test-token".to_string()),
            owner_telegram_id: Some(1),
            llm_base_url: "https://api.example.com/v1".to_string(),
            llm_api_key: Some("sk-test".to_string()),
            llm_model: "test-model".to_string(),
            llm_max_iterations: 5,
            database_url: Some("postgres://u:p@db.example:5432/app".to_string()),
            db_max_connections: 10,
            db_connect_timeout: Duration::from_secs(10),
            session_ttl: Duration::from_secs(7200),
            session_history_limit: 15,
            rate_limit_per_min: 10,
            whisper_model_path: "models/ggml-base.bin".to_string(),
            whisper_language: "auto".to_string(),
            port: Some(8080),
        }
    }

    #[test]
    fn health_liveness_is_200_even_when_disconnected() {
        let cfg = test_config();
        let health = HealthState::default(); // telegram=false, db=false
        let r = route("GET", "/health", &cfg, &health);
        assert_eq!(r.status, 200);
        assert!(r.body.contains("degraded"));
        assert!(r.body.contains("\"telegram_connected\":false"));
    }

    #[test]
    fn ready_is_503_until_both_adapters_connect_then_200() {
        let cfg = test_config();
        let health = HealthState::default();

        assert_eq!(route("GET", "/ready", &cfg, &health).status, 503);

        health.set_telegram(true);
        // DB still disconnected: not ready.
        assert_eq!(route("GET", "/ready", &cfg, &health).status, 503);

        health.set_db(true);
        let ready = route("GET", "/ready", &cfg, &health);
        assert_eq!(ready.status, 200);
        assert!(ready.body.contains("\"status\":\"ok\""));
    }

    #[test]
    fn unknown_path_and_unimplemented_metrics_are_404() {
        let cfg = test_config();
        let health = HealthState::default();
        assert_eq!(route("GET", "/nope", &cfg, &health).status, 404);
        // /metrics is not built yet; it must not return a fake 200 health body.
        assert_eq!(route("GET", "/metrics", &cfg, &health).status, 404);
    }

    #[test]
    fn wrong_method_on_known_path_is_405_with_allow() {
        let cfg = test_config();
        let health = HealthState::default();

        let post = route("POST", "/health", &cfg, &health);
        assert_eq!(post.status, 405);
        assert_eq!(post.allow, Some("GET, HEAD"));

        assert_eq!(route("DELETE", "/ready", &cfg, &health).status, 405);
    }

    #[test]
    fn head_response_has_headers_but_no_body() {
        let cfg = test_config();
        let health = HealthState::default();
        let http = route("HEAD", "/health", &cfg, &health).to_http(true);
        assert!(http.starts_with("HTTP/1.1 200 OK"));
        assert!(http.contains("Content-Length:"));
        assert!(http.ends_with("\r\n\r\n"));
    }

    #[test]
    fn missing_config_degrades_even_with_live_sockets() {
        let mut cfg = test_config();
        cfg.telegram_bot_token = None;
        cfg.owner_telegram_id = None;
        cfg.llm_api_key = None;

        let health = HealthState::default();
        health.set_telegram(true);
        health.set_db(true);

        let r = route("GET", "/ready", &cfg, &health);
        assert_eq!(r.status, 503);
        assert!(r.body.contains("TELEGRAM_BOT_TOKEN"));
        assert!(r.body.contains("OWNER_TELEGRAM_ID"));
        assert!(r.body.contains("LLM_API_KEY"));
    }
}
