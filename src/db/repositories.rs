//! Repository layer: one struct per table, all SQL confined to this module.
//!
//! Methods use runtime queries (`sqlx::query` / `query_as` / `query_scalar`),
//! never the compile-time checked `query!` macro, so offline builds need no
//! live database and no `.sqlx/` cache. Query *behaviour* against PostgreSQL is
//! `VERIFICATION_REQUIRED`; the `#[ignore]` live suite exercises it.

use serde_json::{json, Value};
use sqlx::postgres::PgPool;

use super::models::{ConversationRow, GroupRow, MessageRow, UserRow};

const HISTORY_QUERY: &str = "SELECT \
     m.id, m.conversation_id, m.external_message_id, m.sender_user_id, \
     u.telegram_id AS sender_telegram_id, m.role, m.content, \
     m.tool_call_id, m.tool_name, m.metadata, m.created_at \
     FROM messages m \
     LEFT JOIN users u ON u.id = m.sender_user_id \
     WHERE m.conversation_id = $1 \
       AND m.role IN ('user','assistant') \
       AND m.content <> '' \
     ORDER BY m.id DESC \
     LIMIT $2";

const PAGE_QUERY: &str = "SELECT \
     m.id, m.conversation_id, m.external_message_id, m.sender_user_id, \
     u.telegram_id AS sender_telegram_id, m.role, m.content, \
     m.tool_call_id, m.tool_name, m.metadata, m.created_at \
     FROM messages m \
     LEFT JOIN users u ON u.id = m.sender_user_id \
     WHERE m.conversation_id = $1 AND m.id < $2 \
     ORDER BY m.id DESC \
     LIMIT $3";

#[derive(Clone)]
pub struct UserRepository {
    pool: PgPool,
}

impl UserRepository {
    pub fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    /// Insert or update a Telegram user, returning the durable row.
    pub async fn upsert_telegram(
        &self,
        telegram_id: i64,
        username: Option<&str>,
        display_name: Option<&str>,
    ) -> Result<UserRow, sqlx::Error> {
        sqlx::query_as::<_, UserRow>(
            "INSERT INTO users (telegram_id, username, display_name) \
             VALUES ($1, $2, $3) \
             ON CONFLICT (telegram_id) DO UPDATE \
               SET username = EXCLUDED.username, \
                   display_name = EXCLUDED.display_name, \
                   updated_at = now() \
             RETURNING id, telegram_id, username, display_name, status, created_at, updated_at",
        )
        .bind(telegram_id)
        .bind(username)
        .bind(display_name)
        .fetch_one(&self.pool)
        .await
    }

    pub async fn find_by_telegram(&self, telegram_id: i64) -> Result<Option<UserRow>, sqlx::Error> {
        sqlx::query_as::<_, UserRow>(
            "SELECT id, telegram_id, username, display_name, status, created_at, updated_at \
             FROM users WHERE telegram_id = $1",
        )
        .bind(telegram_id)
        .fetch_optional(&self.pool)
        .await
    }
}

#[derive(Clone)]
pub struct GroupRepository {
    pool: PgPool,
}

impl GroupRepository {
    pub fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    /// Insert or update a Telegram group/channel, returning the durable row.
    pub async fn upsert_chat(
        &self,
        telegram_chat_id: i64,
        title: Option<&str>,
        group_type: &str,
    ) -> Result<GroupRow, sqlx::Error> {
        sqlx::query_as::<_, GroupRow>(
            "INSERT INTO groups (telegram_chat_id, title, group_type) \
             VALUES ($1, $2, $3) \
             ON CONFLICT (telegram_chat_id) DO UPDATE \
               SET title = EXCLUDED.title, \
                   group_type = EXCLUDED.group_type, \
                   updated_at = now() \
             RETURNING id, telegram_chat_id, title, group_type, is_active, settings, created_at, updated_at",
        )
        .bind(telegram_chat_id)
        .bind(title)
        .bind(group_type)
        .fetch_one(&self.pool)
        .await
    }
}

#[derive(Clone)]
pub struct ConversationRepository {
    pool: PgPool,
}

impl ConversationRepository {
    pub fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    /// Find the durable conversation for a platform/external chat, creating it
    /// on first contact. Idempotent on `(platform, external_chat_id)`.
    pub async fn find_or_create(
        &self,
        platform: &str,
        external_chat_id: &str,
        user_id: Option<i64>,
        group_id: Option<i64>,
    ) -> Result<ConversationRow, sqlx::Error> {
        sqlx::query_as::<_, ConversationRow>(
            "INSERT INTO conversations (platform, external_chat_id, user_id, group_id) \
             VALUES ($1, $2, $3, $4) \
             ON CONFLICT (platform, external_chat_id) DO UPDATE \
               SET updated_at = now() \
             RETURNING id, platform, external_chat_id, user_id, group_id, status, created_at, updated_at",
        )
        .bind(platform)
        .bind(external_chat_id)
        .bind(user_id)
        .bind(group_id)
        .fetch_one(&self.pool)
        .await
    }
}

#[derive(Clone)]
pub struct MessageRepository {
    pool: PgPool,
}

impl MessageRepository {
    pub fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    /// Idempotent message insert.
    ///
    /// Returns `Some(id)` when a row was inserted, or `None` when a unique
    /// constraint already had the row (duplicate external Telegram message id
    /// or duplicate tool call result). `ON CONFLICT DO NOTHING` without an
    /// explicit arbiter covers both partial unique indexes.
    #[allow(clippy::too_many_arguments)]
    pub async fn insert_idempotent(
        &self,
        conversation_id: i64,
        external_message_id: Option<i64>,
        sender_user_id: Option<i64>,
        role: &str,
        content: &str,
        tool_call_id: Option<&str>,
        tool_name: Option<&str>,
        metadata: Option<&Value>,
    ) -> Result<Option<i64>, sqlx::Error> {
        let metadata = metadata.cloned().unwrap_or_else(|| json!({}));
        sqlx::query_scalar::<_, i64>(
            "INSERT INTO messages \
               (conversation_id, external_message_id, sender_user_id, role, content, \
                tool_call_id, tool_name, metadata) \
             VALUES ($1, $2, $3, $4, $5, $6, $7, $8) \
             ON CONFLICT DO NOTHING \
             RETURNING id",
        )
        .bind(conversation_id)
        .bind(external_message_id)
        .bind(sender_user_id)
        .bind(role)
        .bind(content)
        .bind(tool_call_id)
        .bind(tool_name)
        .bind(metadata)
        .fetch_optional(&self.pool)
        .await
    }

    /// Last `limit` conversational text turns, oldest→newest.
    ///
    /// Tool/system rows and empty assistant tool-call requests are excluded from
    /// the hot text window (they remain durable in `messages`); ordering is by
    /// monotonic message id, not HashMap iteration or wall-clock arrival.
    pub async fn recent_text_history(
        &self,
        conversation_id: i64,
        limit: i64,
    ) -> Result<Vec<MessageRow>, sqlx::Error> {
        let mut rows = sqlx::query_as::<_, MessageRow>(HISTORY_QUERY)
            .bind(conversation_id)
            .bind(limit.max(1))
            .fetch_all(&self.pool)
            .await?;
        rows.reverse();
        Ok(rows)
    }

    /// Keyset pagination: messages older than `before_id`, newest→oldest.
    pub async fn page_before(
        &self,
        conversation_id: i64,
        before_id: i64,
        limit: i64,
    ) -> Result<Vec<MessageRow>, sqlx::Error> {
        sqlx::query_as::<_, MessageRow>(PAGE_QUERY)
            .bind(conversation_id)
            .bind(before_id)
            .bind(limit.max(1))
            .fetch_all(&self.pool)
            .await
    }
}

#[derive(Clone)]
pub struct UsageRepository {
    pool: PgPool,
}

impl UsageRepository {
    pub fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    /// Record one turn's provider/model/token/duration/status telemetry.
    #[allow(clippy::too_many_arguments)]
    pub async fn record(
        &self,
        user_id: Option<i64>,
        conversation_id: Option<i64>,
        provider: &str,
        model: &str,
        input_tokens: i64,
        output_tokens: i64,
        total_tokens: i64,
        duration_ms: Option<i64>,
        status: &str,
        error_code: Option<&str>,
    ) -> Result<i64, sqlx::Error> {
        sqlx::query_scalar::<_, i64>(
            "INSERT INTO usage_records \
               (user_id, conversation_id, provider, model, input_tokens, output_tokens, \
                total_tokens, duration_ms, status, error_code) \
             VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) \
             RETURNING id",
        )
        .bind(user_id)
        .bind(conversation_id)
        .bind(provider)
        .bind(model)
        .bind(input_tokens)
        .bind(output_tokens)
        .bind(total_tokens)
        .bind(duration_ms)
        .bind(status)
        .bind(error_code)
        .fetch_one(&self.pool)
        .await
    }
}
