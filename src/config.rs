//! Runtime configuration loaded from the environment / `.env`.
//!
//! No LLM provider is hardcoded: `LLM_BASE_URL`, `LLM_API_KEY`, and
//! `LLM_MODEL` drive an OpenAI-compatible Chat Completions + Tool Calling
//! client. Secrets are never logged.

use std::str::FromStr;
use std::time::Duration;

/// Parsed process configuration.
#[derive(Debug, Clone)]
pub struct Config {
    /// Telegram bot token from @BotFather. `None` when unset (build/test only).
    pub telegram_bot_token: Option<String>,
    /// Numeric owner user id. Owner-only tools fail closed when this is `None`.
    pub owner_telegram_id: Option<i64>,

    pub llm_base_url: String,
    pub llm_api_key: Option<String>,
    pub llm_model: String,
    /// Max tool-calling model rounds per turn before the loop is stopped.
    pub llm_max_iterations: u32,

    pub database_url: Option<String>,
    /// Max pooled PostgreSQL connections.
    pub db_max_connections: u32,
    /// PostgreSQL connect/acquire timeout.
    pub db_connect_timeout: Duration,

    /// Hot-session idle TTL before eviction.
    pub session_ttl: Duration,
    /// Maximum messages retained per chat history window.
    pub session_history_limit: usize,
    /// Per-user inbound rate limit (messages per minute).
    pub rate_limit_per_min: u32,

    pub whisper_model_path: String,
    pub whisper_language: String,

    /// Optional HTTP health port (Render sets `PORT`).
    pub port: Option<u16>,
}

/// Read a trimmed, non-empty environment variable.
fn env_str(key: &str) -> Option<String> {
    std::env::var(key)
        .ok()
        .map(|v| v.trim().to_owned())
        .filter(|v| !v.is_empty())
}

/// Parse an environment variable, falling back to `default` when unset.
fn env_parse<T>(key: &str, default: T) -> anyhow::Result<T>
where
    T: FromStr,
    T::Err: std::fmt::Display,
{
    match env_str(key) {
        None => Ok(default),
        Some(raw) => raw
            .parse::<T>()
            .map_err(|e| anyhow::anyhow!("invalid value for {key}={raw:?}: {e}")),
    }
}

/// Parse an optional numeric environment variable (`None` when unset).
fn env_parse_opt<T>(key: &str) -> anyhow::Result<Option<T>>
where
    T: FromStr,
    T::Err: std::fmt::Display,
{
    match env_str(key) {
        None => Ok(None),
        Some(raw) => raw
            .parse::<T>()
            .map(Some)
            .map_err(|e| anyhow::anyhow!("invalid value for {key}={raw:?}: {e}")),
    }
}

/// Normalize `OWNER_TELEGRAM_ID`.
///
/// Returns `None` (owner-only tools disabled, fail-closed) when the value is
/// unset, empty/whitespace, `0`, negative, or not an integer. A valid positive
/// Telegram user id returns `Some(id)`. Invalid input is not a hard startup
/// error so a bad placeholder never prevents the service from booting.
pub fn normalize_owner_id(raw: Option<&str>) -> Option<i64> {
    let value = raw?.trim();
    if value.is_empty() {
        return None;
    }
    match value.parse::<i64>() {
        Ok(id) if id > 0 => Some(id),
        // 0 / negative placeholder, or unparseable: no owner.
        _ => None,
    }
}

/// Validate a PostgreSQL URL scheme without echoing secrets.
pub fn validate_database_url(url: &str) -> Result<(), String> {
    let trimmed = url.trim();
    if trimmed.is_empty() {
        return Err("DATABASE_URL is empty".to_owned());
    }
    if trimmed.starts_with("postgres://") || trimmed.starts_with("postgresql://") {
        Ok(())
    } else {
        Err("DATABASE_URL must start with postgres:// or postgresql://".to_owned())
    }
}

impl Config {
    /// Load and validate configuration from the process environment.
    pub fn from_env() -> anyhow::Result<Self> {
        // Fail-closed owner id: unset/empty/0/negative/non-numeric all mean
        // "no owner". Invalid input warns and disables owner-only tools; it is
        // never a hard startup error/exit.
        let owner_raw = env_str("OWNER_TELEGRAM_ID");
        let owner_telegram_id = normalize_owner_id(owner_raw.as_deref());
        if owner_raw.is_some() && owner_telegram_id.is_none() {
            tracing::warn!(
                "OWNER_TELEGRAM_ID is empty, 0, negative, or not an integer; \
                 owner-only tools are disabled (fail-closed)"
            );
        }

        Ok(Self {
            telegram_bot_token: env_str("TELEGRAM_BOT_TOKEN"),
            owner_telegram_id,
            llm_base_url: env_str("LLM_BASE_URL")
                .unwrap_or_else(|| "https://api.openai.com/v1".to_owned()),
            llm_api_key: env_str("LLM_API_KEY"),
            llm_model: env_str("LLM_MODEL").unwrap_or_else(|| "gpt-4o-mini".to_owned()),
            llm_max_iterations: env_parse("LLM_MAX_TOOL_ITERATIONS", 5u32)?,
            database_url: env_str("DATABASE_URL"),
            db_max_connections: env_parse("DATABASE_MAX_CONNECTIONS", 10u32)?.max(1),
            db_connect_timeout: Duration::from_secs(env_parse(
                "DATABASE_CONNECT_TIMEOUT_SECS",
                10u64,
            )?),
            session_ttl: Duration::from_secs(env_parse("SESSION_TTL_SECONDS", 7200u64)?),
            session_history_limit: env_parse("SESSION_HISTORY_LIMIT", 15usize)?,
            rate_limit_per_min: env_parse("RATE_LIMIT_PER_MIN", 10u32)?,
            whisper_model_path: env_str("WHISPER_MODEL_PATH")
                .unwrap_or_else(|| "models/ggml-base.bin".to_owned()),
            whisper_language: env_str("WHISPER_LANGUAGE").unwrap_or_else(|| "auto".to_owned()),
            port: env_parse_opt("PORT")?,
        })
    }

    /// Fail-closed owner check: if no owner id is configured, nobody is owner.
    pub fn is_owner(&self, user_id: i64) -> bool {
        self.owner_telegram_id == Some(user_id)
    }
}

#[cfg(test)]
mod tests {
    use super::{normalize_owner_id, validate_database_url};

    #[test]
    fn owner_id_normalization() {
        // Unset / empty / whitespace.
        assert_eq!(normalize_owner_id(None), None);
        assert_eq!(normalize_owner_id(Some("")), None);
        assert_eq!(normalize_owner_id(Some("   ")), None);
        // Placeholder / non-positive / invalid values are "no owner".
        assert_eq!(normalize_owner_id(Some("0")), None);
        assert_eq!(normalize_owner_id(Some("-5")), None);
        assert_eq!(normalize_owner_id(Some("not-a-number")), None);
        // Valid positive ids are trimmed and parsed.
        assert_eq!(normalize_owner_id(Some("12345")), Some(12345));
        assert_eq!(normalize_owner_id(Some("  12345  ")), Some(12345));
    }

    #[test]
    fn database_url_validation() {
        assert!(validate_database_url("postgres://u:p@host:5432/db").is_ok());
        assert!(validate_database_url("postgresql://u:p@host/db").is_ok());
        assert!(validate_database_url("").is_err());
        assert!(validate_database_url("mysql://host/db").is_err());
        assert!(validate_database_url("not-a-url").is_err());
    }
}
