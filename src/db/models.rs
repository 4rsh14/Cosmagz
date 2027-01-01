//! Row types decoded from PostgreSQL.
//!
//! These mirror `migrations/0001_init.sql`. Enum-like TEXT columns are kept as
//! `String` in the row (the database enforces the allowed values via CHECK
//! constraints) and mapped to the session/domain enums where needed, so the
//! repository layer does not depend on sqlx enum macros.

use chrono::{DateTime, Utc};
use serde_json::Value;
use sqlx::FromRow;

/// `users` row.
#[derive(Debug, Clone, FromRow)]
pub struct UserRow {
    pub id: i64,
    pub telegram_id: Option<i64>,
    pub username: Option<String>,
    pub display_name: Option<String>,
    pub status: String,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
}

/// `groups` row.
#[derive(Debug, Clone, FromRow)]
pub struct GroupRow {
    pub id: i64,
    pub telegram_chat_id: i64,
    pub title: Option<String>,
    pub group_type: String,
    pub is_active: bool,
    pub settings: Value,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
}

/// `conversations` row.
#[derive(Debug, Clone, FromRow)]
pub struct ConversationRow {
    pub id: i64,
    pub platform: String,
    pub external_chat_id: String,
    pub user_id: Option<i64>,
    pub group_id: Option<i64>,
    pub status: String,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
}

/// `messages` row.
///
/// `sender_telegram_id` is not a column on `messages`; it is the joined
/// `users.telegram_id` used to rebuild a [`crate::session::ChatMessage`] with the
/// Telegram user id the hot session expects.
#[derive(Debug, Clone, FromRow)]
pub struct MessageRow {
    pub id: i64,
    pub conversation_id: i64,
    pub external_message_id: Option<i64>,
    pub sender_user_id: Option<i64>,
    pub sender_telegram_id: Option<i64>,
    pub role: String,
    pub content: String,
    pub tool_call_id: Option<String>,
    pub tool_name: Option<String>,
    pub metadata: Value,
    pub created_at: DateTime<Utc>,
}

/// `usage_records` row.
#[derive(Debug, Clone, FromRow)]
pub struct UsageRow {
    pub id: i64,
    pub user_id: Option<i64>,
    pub conversation_id: Option<i64>,
    pub provider: String,
    pub model: String,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub total_tokens: i64,
    pub duration_ms: Option<i64>,
    pub status: String,
    pub error_code: Option<String>,
    pub created_at: DateTime<Utc>,
}
