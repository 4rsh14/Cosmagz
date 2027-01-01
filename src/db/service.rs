//! Application service for persistence: transactions, session hydration, turn commits.
//!
//! No SQL outside `repositories`; the LLM provider/runtime never imports this.

use std::collections::HashMap;

use serde_json::json;
use sqlx::postgres::PgPool;

use super::models::{ConversationRow, GroupRow, UserRow};
use super::repositories::{
    ConversationRepository, GroupRepository, MessageRepository, UsageRepository, UserRepository,
};
use super::DbError;
use crate::llm::{TurnOutcome, WireMessage};
use crate::session::{ChatId, ChatMessage, SessionStore, UserId};

/// Durable row values recorded for one completed LLM turn.
#[derive(Debug, Clone)]
pub struct TurnPersistence {
    pub provider: String,
    pub model: String,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub total_tokens: i64,
    pub duration_ms: i64,
    pub status: String,
    pub error_code: Option<String>,
    pub transcript: Vec<WireMessage>,
}

impl From<&TurnOutcome> for TurnPersistence {
    fn from(outcome: &TurnOutcome) -> Self {
        Self {
            provider: outcome.provider.clone(),
            model: outcome.model.clone(),
            input_tokens: outcome.usage.prompt_tokens as i64,
            output_tokens: outcome.usage.completion_tokens as i64,
            total_tokens: outcome.usage.total_tokens as i64,
            duration_ms: outcome.duration_ms as i64,
            status: "ok".to_owned(),
            error_code: None,
            transcript: outcome.transcript.clone(),
        }
    }
}

#[derive(Clone)]
pub struct PersistenceService {
    pool: PgPool,
    pub users: UserRepository,
    pub groups: GroupRepository,
    pub conversations: ConversationRepository,
    pub messages: MessageRepository,
    pub usage: UsageRepository,
}

impl PersistenceService {
    pub fn new(pool: PgPool) -> Self {
        Self {
            users: UserRepository::new(pool.clone()),
            groups: GroupRepository::new(pool.clone()),
            conversations: ConversationRepository::new(pool.clone()),
            messages: MessageRepository::new(pool.clone()),
            usage: UsageRepository::new(pool.clone()),
            pool,
        }
    }

    pub fn pool(&self) -> &PgPool {
        &self.pool
    }

    pub async fn upsert_telegram_user(
        &self,
        telegram_id: i64,
        username: Option<&str>,
        display_name: Option<&str>,
    ) -> Result<UserRow, DbError> {
        self.users
            .upsert_telegram(telegram_id, username, display_name)
            .await
            .map_err(DbError::from)
    }

    pub async fn upsert_telegram_group(
        &self,
        telegram_chat_id: i64,
        title: Option<&str>,
        group_type: &str,
    ) -> Result<GroupRow, DbError> {
        self.groups
            .upsert_chat(telegram_chat_id, title, group_type)
            .await
            .map_err(DbError::from)
    }

    pub async fn find_or_create_conversation(
        &self,
        platform: &str,
        external_chat_id: &str,
        user_id: Option<i64>,
        group_id: Option<i64>,
    ) -> Result<ConversationRow, DbError> {
        self.conversations
            .find_or_create(platform, external_chat_id, user_id, group_id)
            .await
            .map_err(DbError::from)
    }

    /// Persist an inbound Telegram user message idempotently.
    /// Returns `false` when the external message id was already stored.
    pub async fn record_inbound_user(
        &self,
        conversation_id: i64,
        external_message_id: Option<i64>,
        sender_user_id: Option<i64>,
        content: &str,
    ) -> Result<bool, DbError> {
        let inserted = self
            .messages
            .insert_idempotent(
                conversation_id,
                external_message_id,
                sender_user_id,
                "user",
                content,
                None,
                None,
                None,
            )
            .await?;
        Ok(inserted.is_some())
    }

    /// Load recent durable text history into the hot session cache.
    pub async fn hydrate_session(
        &self,
        conversation_id: i64,
        chat: ChatId,
        sessions: &SessionStore,
        limit: i64,
    ) -> Result<usize, DbError> {
        let rows = self
            .messages
            .recent_text_history(conversation_id, limit)
            .await?;
        let count = rows.len();
        let messages = rows
            .into_iter()
            .filter_map(|row| match row.role.as_str() {
                "user" => Some(ChatMessage {
                    role: crate::session::Role::User,
                    user_id: row.sender_telegram_id.map(UserId),
                    content: row.content,
                    at: row.created_at,
                    source_file: None,
                }),
                "assistant" => Some(ChatMessage {
                    role: crate::session::Role::Assistant,
                    user_id: None,
                    content: row.content,
                    at: row.created_at,
                    source_file: None,
                }),
                _ => None,
            })
            .collect();
        sessions.replace_history(chat, messages).await;
        Ok(count)
    }

    /// Atomically persist a turn transcript + usage and touch the conversation.
    pub async fn commit_turn(
        &self,
        conversation_id: i64,
        sender_user_id: Option<i64>,
        turn: &TurnPersistence,
    ) -> Result<(), DbError> {
        let mut tx = self.pool.begin().await?;

        let mut tool_name_by_call: HashMap<String, String> = HashMap::new();
        for msg in &turn.transcript {
            if let Some(calls) = &msg.tool_calls {
                for call in calls {
                    tool_name_by_call.insert(call.id.clone(), call.function.name.clone());
                }
            }
        }

        for msg in &turn.transcript {
            match msg.role.as_str() {
                "assistant" => {
                    let meta = msg
                        .tool_calls
                        .as_ref()
                        .map(|calls| json!({ "tool_calls": calls }));
                    sqlx::query(
                        "INSERT INTO messages \
                           (conversation_id, sender_user_id, role, content, metadata) \
                         VALUES ($1, $2, 'assistant', $3, $4) \
                         ON CONFLICT DO NOTHING",
                    )
                    .bind(conversation_id)
                    .bind(sender_user_id)
                    .bind(msg.content.as_deref().unwrap_or(""))
                    .bind(meta.unwrap_or_else(|| json!({})))
                    .execute(&mut *tx)
                    .await?;
                }
                "tool" => {
                    let tool_call_id = msg.tool_call_id.as_deref();
                    let tool_name = tool_call_id
                        .and_then(|id| tool_name_by_call.get(id))
                        .map(String::as_str);
                    sqlx::query(
                        "INSERT INTO messages \
                           (conversation_id, sender_user_id, role, content, tool_call_id, tool_name, metadata) \
                         VALUES ($1, $2, 'tool', $3, $4, $5, $6) \
                         ON CONFLICT DO NOTHING",
                    )
                    .bind(conversation_id)
                    .bind(sender_user_id)
                    .bind(msg.content.as_deref().unwrap_or(""))
                    .bind(tool_call_id)
                    .bind(tool_name)
                    .bind(json!({}))
                    .execute(&mut *tx)
                    .await?;
                }
                _ => {} // user row is recorded separately via record_inbound_user
            }
        }

        sqlx::query(
            "INSERT INTO usage_records \
               (user_id, conversation_id, provider, model, input_tokens, output_tokens, \
                total_tokens, duration_ms, status, error_code) \
             VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)",
        )
        .bind(sender_user_id)
        .bind(conversation_id)
        .bind(&turn.provider)
        .bind(&turn.model)
        .bind(turn.input_tokens)
        .bind(turn.output_tokens)
        .bind(turn.total_tokens)
        .bind(turn.duration_ms)
        .bind(&turn.status)
        .bind(turn.error_code.as_deref())
        .execute(&mut *tx)
        .await?;

        sqlx::query("UPDATE conversations SET updated_at = now() WHERE id = $1")
            .bind(conversation_id)
            .execute(&mut *tx)
            .await?;

        tx.commit().await?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::TurnPersistence;
    use crate::llm::{TurnOutcome, Usage, WireMessage};

    #[test]
    fn turn_outcome_maps_to_persistence() {
        let outcome = TurnOutcome {
            content: "hi".to_owned(),
            usage: Usage {
                prompt_tokens: 1,
                completion_tokens: 2,
                total_tokens: 3,
            },
            model_calls: 1,
            tool_calls_executed: 0,
            provider: "openai-compatible".to_owned(),
            model: "gpt-test".to_owned(),
            duration_ms: 42,
            transcript: vec![WireMessage {
                role: "assistant".to_owned(),
                content: Some("hi".to_owned()),
                tool_calls: None,
                tool_call_id: None,
                name: None,
            }],
        };
        let p = TurnPersistence::from(&outcome);
        assert_eq!(p.provider, "openai-compatible");
        assert_eq!(p.model, "gpt-test");
        assert_eq!(p.total_tokens, 3);
        assert_eq!(p.duration_ms, 42);
        assert_eq!(p.status, "ok");
        assert_eq!(p.transcript.len(), 1);
    }
}
