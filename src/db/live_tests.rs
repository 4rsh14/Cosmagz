//! Live PostgreSQL suite (BLOCKED without a real DB).
//!
//! Run with: `TEST_DATABASE_URL=postgres://... cargo test --offline -- --ignored`
//! These tests are compiled by the offline gate but never run without a DB.

use crate::db::{Database, PersistenceService, TurnPersistence};
use crate::llm::{FunctionCall, ToolCall, WireMessage};
use crate::session::{ChatId, SessionStore};
use std::time::Duration;

async fn connect() -> Database {
    let url = std::env::var("TEST_DATABASE_URL")
        .or_else(|_| std::env::var("DATABASE_URL"))
        .expect("TEST_DATABASE_URL or DATABASE_URL must be set for #[ignore] live DB tests");
    Database::connect(&url, 2, Duration::from_secs(5))
        .await
        .expect("live test DB connect/migrate")
}

#[tokio::test]
#[ignore = "needs live PostgreSQL (TEST_DATABASE_URL)"]
async fn live_user_conversation_message_usage_roundtrip() {
    let db = connect().await;
    let svc = PersistenceService::new(db.pool().clone());
    let user = svc
        .upsert_telegram_user(9_000_001, Some("cosmags_test"), Some("Cosmags Test"))
        .await
        .expect("upsert user");
    let conv = svc
        .find_or_create_conversation("telegram", "test-chat-9000001", Some(user.id), None)
        .await
        .expect("conversation");
    let inserted = svc
        .record_inbound_user(conv.id, Some(1001), Some(user.id), "hello")
        .await
        .expect("insert inbound");
    assert!(inserted);
    let dup = svc
        .record_inbound_user(conv.id, Some(1001), Some(user.id), "hello")
        .await
        .expect("dup insert");
    assert!(!dup, "duplicate external_message_id must be ignored");

    let turn = TurnPersistence {
        provider: "openai-compatible".to_owned(),
        model: "test-model".to_owned(),
        input_tokens: 10,
        output_tokens: 5,
        total_tokens: 15,
        duration_ms: 12,
        status: "ok".to_owned(),
        error_code: None,
        transcript: vec![
            WireMessage {
                role: "assistant".to_owned(),
                content: None,
                tool_calls: Some(vec![ToolCall {
                    id: "call-1".to_owned(),
                    kind: "function".to_owned(),
                    function: FunctionCall {
                        name: "shell_exec".to_owned(),
                        arguments: "{}".to_owned(),
                    },
                }]),
                tool_call_id: None,
                name: None,
            },
            WireMessage {
                role: "tool".to_owned(),
                content: Some("ok".to_owned()),
                tool_calls: None,
                tool_call_id: Some("call-1".to_owned()),
                name: None,
            },
            WireMessage {
                role: "assistant".to_owned(),
                content: Some("done".to_owned()),
                tool_calls: None,
                tool_call_id: None,
                name: None,
            },
        ],
    };
    svc.commit_turn(conv.id, Some(user.id), &turn)
        .await
        .expect("commit turn");

    let history = svc
        .messages
        .recent_text_history(conv.id, 10)
        .await
        .expect("history");
    assert!(history
        .iter()
        .any(|m| m.role == "user" && m.content == "hello"));
    assert!(history
        .iter()
        .any(|m| m.role == "assistant" && m.content == "done"));

    let sessions = SessionStore::new(Duration::from_secs(3600), 15);
    let hydrated = svc
        .hydrate_session(conv.id, ChatId(9_000_001), &sessions, 10)
        .await
        .expect("hydrate");
    assert!(hydrated >= 2);
    let msgs = sessions.history(ChatId(9_000_001)).await;
    assert!(msgs.iter().any(|m| m.content == "hello"));
}

#[tokio::test]
#[ignore = "needs live PostgreSQL (TEST_DATABASE_URL)"]
async fn live_idempotent_tool_call_and_tx_rollback() {
    let db = connect().await;
    let pool = db.pool().clone();
    let svc = PersistenceService::new(pool.clone());
    let conv = svc
        .find_or_create_conversation("telegram", "test-chat-rollback", None, None)
        .await
        .expect("conversation");

    let before: i64 =
        sqlx::query_scalar("SELECT COUNT(*) FROM usage_records WHERE conversation_id = $1")
            .bind(conv.id)
            .fetch_one(&pool)
            .await
            .unwrap();

    // Force a transaction failure by violating role CHECK inside a tx.
    let mut tx = pool.begin().await.unwrap();
    sqlx::query("INSERT INTO messages (conversation_id, role, content) VALUES ($1, 'user', 'x')")
        .bind(conv.id)
        .execute(&mut *tx)
        .await
        .unwrap();
    let bad = sqlx::query(
        "INSERT INTO messages (conversation_id, role, content) VALUES ($1, 'badrole', 'y')",
    )
    .bind(conv.id)
    .execute(&mut *tx)
    .await;
    assert!(bad.is_err());
    drop(tx); // rollback

    let after: i64 = sqlx::query_scalar(
        "SELECT COUNT(*) FROM messages WHERE conversation_id = $1 AND content = 'x'",
    )
    .bind(conv.id)
    .fetch_one(&pool)
    .await
    .unwrap();
    assert_eq!(after, 0, "rolled-back insert must not persist");

    let after_usage: i64 =
        sqlx::query_scalar("SELECT COUNT(*) FROM usage_records WHERE conversation_id = $1")
            .bind(conv.id)
            .fetch_one(&pool)
            .await
            .unwrap();
    assert_eq!(before, after_usage);
}

#[tokio::test]
#[ignore = "needs live PostgreSQL (TEST_DATABASE_URL)"]
async fn live_connection_error_is_reported() {
    let err = Database::connect(
        "postgres://bad:bad@127.0.0.1:1/bad",
        1,
        Duration::from_millis(200),
    )
    .await;
    assert!(err.is_err());
}
