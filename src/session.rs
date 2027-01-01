//! Per-chat in-memory hot sessions.
//!
//! The state container is [`SessionStore`], wrapping
//! `Arc<RwLock<HashMap<ChatId, UserSession>>>`. The **only** key is
//! [`ChatId`]; there is no global "current user".
//!
//! History rule: every message of a chat is stored under that chat's id,
//! regardless of author. In a private chat the chat is the single user; in a
//! group/channel the same key holds all authors, giving the "last N messages
//! of the chat regardless of author" window. The oldest entries are trimmed
//! on every insert so memory stays bounded.

use chrono::{DateTime, Duration as ChronoDuration, Utc};
use std::collections::{HashMap, VecDeque};
use std::sync::Arc;
use std::time::Duration as StdDuration;
use tokio::sync::RwLock;
use tracing::debug;

/// Telegram chat id (private chat, group, or channel). Newtype around `i64`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct ChatId(pub i64);

/// Telegram user id. Newtype around `i64`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct UserId(pub i64);

/// Message role in a chat history.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Role {
    User,
    Assistant,
    Tool,
}

impl Role {
    /// Wire/storage representation (`messages.role`).
    pub fn as_str(self) -> &'static str {
        match self {
            Role::User => "user",
            Role::Assistant => "assistant",
            Role::Tool => "tool",
        }
    }
}

/// A single history entry.
///
/// This is the domain type, deliberately independent of teloxide's
/// `Message` so session logic compiles and is testable without the Telegram
/// client. The Telegram adapter maps real updates into this type.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChatMessage {
    pub role: Role,
    /// Author when known (user/tool messages); assistant messages have none.
    pub user_id: Option<UserId>,
    pub content: String,
    pub at: DateTime<Utc>,
    /// Original uploaded filename for multimodal inputs (voice/image/video).
    pub source_file: Option<String>,
}

impl ChatMessage {
    /// Build an inbound user message timestamped now.
    pub fn user(user_id: UserId, content: impl Into<String>) -> Self {
        Self {
            role: Role::User,
            user_id: Some(user_id),
            content: content.into(),
            at: Utc::now(),
            source_file: None,
        }
    }

    /// Build an outbound assistant message timestamped now.
    pub fn assistant(content: impl Into<String>) -> Self {
        Self {
            role: Role::Assistant,
            user_id: None,
            content: content.into(),
            at: Utc::now(),
            source_file: None,
        }
    }

    /// Attach the original filename (e.g. `voice_123.oga`) for multimodal turns.
    pub fn with_source_file(mut self, name: impl Into<String>) -> Self {
        self.source_file = Some(name.into());
        self
    }
}

/// Cumulative token usage for one chat.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct TokenUsage {
    pub prompt: u64,
    pub completion: u64,
}

impl TokenUsage {
    pub fn add(&mut self, prompt: u64, completion: u64) {
        self.prompt += prompt;
        self.completion += completion;
    }

    pub fn total(&self) -> u64 {
        self.prompt + self.completion
    }
}

/// One chat's hot session: bounded history, last activity, and usage.
#[derive(Debug, Clone)]
pub struct UserSession {
    pub chat_id: ChatId,
    pub history: VecDeque<ChatMessage>,
    pub last_active: DateTime<Utc>,
    pub token_usage: TokenUsage,
}

impl UserSession {
    fn new(chat_id: ChatId) -> Self {
        Self {
            chat_id,
            history: VecDeque::new(),
            last_active: Utc::now(),
            token_usage: TokenUsage::default(),
        }
    }

    /// Append a message and trim to the most recent `max_history` entries.
    fn push(&mut self, msg: ChatMessage, max_history: usize) {
        self.history.push_back(msg);
        while self.history.len() > max_history {
            self.history.pop_front();
        }
        self.last_active = Utc::now();
    }

    fn touch(&mut self) {
        self.last_active = Utc::now();
    }
}

/// Shared, cloneable session store.
///
/// Wraps `Arc<RwLock<HashMap<ChatId, UserSession>>>` and exposes the
/// dispatcher-facing operations. Cloning the store shares the same map.
#[derive(Clone)]
pub struct SessionStore {
    sessions: Arc<RwLock<HashMap<ChatId, UserSession>>>,
    ttl: StdDuration,
    max_history: usize,
}

impl SessionStore {
    /// Create an empty store with the given idle TTL and history window.
    pub fn new(ttl: StdDuration, max_history: usize) -> Self {
        Self {
            sessions: Arc::new(RwLock::new(HashMap::new())),
            ttl,
            max_history,
        }
    }

    /// Append a message to a chat's session, creating the session if needed.
    ///
    /// This is the core handle-message path. Concurrent calls for different
    /// chat ids touch disjoint map entries; the write lock is held only for
    /// the duration of the insert/trim.
    pub async fn record_message(&self, chat_id: ChatId, msg: ChatMessage) {
        let mut map = self.sessions.write().await;
        let session = map
            .entry(chat_id)
            .or_insert_with(|| UserSession::new(chat_id));
        session.push(msg, self.max_history);
    }

    /// Record an inbound user message for a chat.
    pub async fn record_user(&self, chat_id: ChatId, user_id: UserId, content: impl Into<String>) {
        self.record_message(chat_id, ChatMessage::user(user_id, content))
            .await;
    }

    /// Add LLM token usage to a chat (no-op if the session has been evicted).
    pub async fn record_usage(&self, chat_id: ChatId, prompt: u64, completion: u64) {
        let mut map = self.sessions.write().await;
        if let Some(session) = map.get_mut(&chat_id) {
            session.token_usage.add(prompt, completion);
            session.touch();
        }
    }

    /// Snapshot a chat's history from oldest to newest. Empty if unknown.
    pub async fn history(&self, chat_id: ChatId) -> Vec<ChatMessage> {
        let map = self.sessions.read().await;
        map.get(&chat_id)
            .map(|s| s.history.iter().cloned().collect())
            .unwrap_or_default()
    }

    /// Snapshot a chat's cumulative token usage.
    pub async fn usage(&self, chat_id: ChatId) -> Option<TokenUsage> {
        let map = self.sessions.read().await;
        map.get(&chat_id).map(|s| s.token_usage.clone())
    }

    /// Number of live sessions.
    pub async fn len(&self) -> usize {
        self.sessions.read().await.len()
    }

    /// Whether no sessions are live.
    pub async fn is_empty(&self) -> bool {
        self.len().await == 0
    }

    /// Clear a chat's in-memory history and usage (`/reset`).
    ///
    /// Returns `true` if a session existed and was reset.
    pub async fn reset(&self, chat_id: ChatId) -> bool {
        let mut map = self.sessions.write().await;
        if let Some(session) = map.get_mut(&chat_id) {
            session.history.clear();
            session.token_usage = TokenUsage::default();
            session.touch();
            true
        } else {
            false
        }
    }

    /// Evict sessions whose last activity is older than the TTL.
    ///
    /// Returns the number removed. Evictions are logged at debug level.
    pub async fn evict_expired(&self) -> usize {
        let ttl_chrono =
            ChronoDuration::from_std(self.ttl).expect("session TTL within chrono range");
        let cutoff = Utc::now() - ttl_chrono;

        let mut map = self.sessions.write().await;
        let before = map.len();
        // Keep sessions active after the cutoff; drop the rest.
        map.retain(|_id, session| session.last_active > cutoff);
        let removed = before - map.len();

        if removed > 0 {
            debug!(
                removed,
                ttl_secs = self.ttl.as_secs(),
                "evicted idle chat sessions"
            );
        }
        removed
    }

    /// Spawn the background eviction loop.
    ///
    /// Production calls this with a 60s interval; tests may pass a shorter
    /// interval. The first (immediate) tick is consumed so nothing is
    /// evicted at boot.
    pub fn spawn_eviction_task(&self, interval: StdDuration) {
        let store = self.clone();
        tokio::spawn(async move {
            let mut ticker = tokio::time::interval(interval);
            // The first interval tick completes immediately; skip it.
            let _ = ticker.tick().await;
            loop {
                let _ = ticker.tick().await;
                store.evict_expired().await;
            }
        });
    }

    /// Replace a chat's hot history with a durable snapshot (oldest->newest).
    ///
    /// Used by DB/session hydration on restart or cache miss. Keeps bounded size.
    pub async fn replace_history(&self, chat_id: ChatId, messages: Vec<ChatMessage>) {
        let mut map = self.sessions.write().await;
        let session = map
            .entry(chat_id)
            .or_insert_with(|| UserSession::new(chat_id));
        session.history.clear();
        for msg in messages {
            session.history.push_back(msg);
        }
        while session.history.len() > self.max_history {
            session.history.pop_front();
        }
        session.last_active = Utc::now();
    }

    /// Test/helper: force a session's last activity into the past.
    #[cfg(test)]
    async fn backdate(&self, chat_id: ChatId, ago: ChronoDuration) {
        let mut map = self.sessions.write().await;
        if let Some(session) = map.get_mut(&chat_id) {
            session.last_active = Utc::now() - ago;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;

    /// Two concurrent message streams for different chat ids must never see
    /// each other's history, and the window must stay bounded.
    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn two_concurrent_chats_never_share_history() {
        let store = SessionStore::new(StdDuration::from_secs(7200), 15);
        let chat_a = ChatId(100);
        let chat_b = ChatId(200);

        // Spawn two concurrent "handle_message" loops on disjoint chat ids.
        let worker_a = {
            let s = store.clone();
            tokio::spawn(async move {
                for i in 0..50u32 {
                    s.record_user(chat_a, UserId(1), format!("a-{i}")).await;
                }
            })
        };
        let worker_b = {
            let s = store.clone();
            tokio::spawn(async move {
                for i in 0..50u32 {
                    s.record_user(chat_b, UserId(2), format!("b-{i}")).await;
                }
            })
        };
        let (res_a, res_b) = tokio::join!(worker_a, worker_b);
        res_a.unwrap();
        res_b.unwrap();

        assert_eq!(store.len().await, 2, "exactly two chat sessions");

        let hist_a = store.history(chat_a).await;
        let hist_b = store.history(chat_b).await;

        // Bounded to the last 15 even though 50 messages were sent.
        assert_eq!(hist_a.len(), 15);
        assert_eq!(hist_b.len(), 15);

        // Every retained entry belongs to the correct author/stream.
        for m in &hist_a {
            assert_eq!(m.user_id, Some(UserId(1)));
            assert!(
                m.content.starts_with("a-"),
                "unexpected A content: {}",
                m.content
            );
        }
        for m in &hist_b {
            assert_eq!(m.user_id, Some(UserId(2)));
            assert!(
                m.content.starts_with("b-"),
                "unexpected B content: {}",
                m.content
            );
        }

        // The retained window is specifically the LAST 15 messages.
        assert_eq!(hist_a.first().unwrap().content.as_str(), "a-35");
        assert_eq!(hist_a.last().unwrap().content.as_str(), "a-49");
        assert_eq!(hist_b.first().unwrap().content.as_str(), "b-35");
        assert_eq!(hist_b.last().unwrap().content.as_str(), "b-49");

        // No content from one chat appears in the other (zero leakage).
        let contents_a: HashSet<&str> = hist_a.iter().map(|m| m.content.as_str()).collect();
        for m in &hist_b {
            assert!(
                !contents_a.contains(m.content.as_str()),
                "chat B message leaked into chat A: {}",
                m.content
            );
        }
    }

    /// Deterministic eviction: a backdated (idle beyond TTL) session is removed.
    #[tokio::test]
    async fn evict_expired_removes_idle_sessions() {
        let store = SessionStore::new(StdDuration::from_secs(1), 15);
        let chat = ChatId(9);
        store.record_user(chat, UserId(1), "old").await;
        assert_eq!(store.len().await, 1);

        // Pretend the session has been idle for 5s against a 1s TTL.
        store.backdate(chat, ChronoDuration::seconds(5)).await;

        let removed = store.evict_expired().await;
        assert_eq!(removed, 1);
        assert_eq!(store.len().await, 0);
    }

    /// Short-sleep integration test: with SESSION_TTL_SECONDS=1 the spawned
    /// background eviction task reaps a live session once it expires.
    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn eviction_task_runs_with_short_ttl() {
        let store = SessionStore::new(StdDuration::from_secs(1), 15);
        // Fast tick for the test; production uses 60s.
        store.spawn_eviction_task(StdDuration::from_millis(100));

        let chat = ChatId(42);
        store.record_user(chat, UserId(7), "temporary").await;
        assert_eq!(store.len().await, 1);

        // Real wall-clock sleep (time is not paused): the 1s TTL elapses and
        // the 100ms interval task evicts the session.
        tokio::time::sleep(StdDuration::from_millis(1500)).await;

        assert_eq!(store.len().await, 0, "expired session was not evicted");
    }
}
