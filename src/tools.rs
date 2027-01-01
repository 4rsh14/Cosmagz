//! LLM function-calling tool trait, invocation context, and owner gating.
//!
//! Every callable capability (shell, system stats, history lookup, trigger
//! registration, scheduling, ...) implements [`Tool`]. The dispatcher is the
//! only place that decides whether a tool may run: owner-only tools are gated
//! by [`ToolContext::is_owner`] **before** [`Tool::call`] is invoked, so the
//! LLM cannot bypass the check through prompt injection or crafted arguments.

use async_trait::async_trait;
use serde_json::Value;

use crate::session::{ChatId, UserId};

/// Trusted per-invocation context.
///
/// Constructed only by [`ToolContext::new`] after the runtime has resolved the
/// authenticated user and the server-side owner id. All fields are private and
/// exposed read-only via getters, so `is_owner` cannot be forged with a struct
/// literal or mutated by a tool/LLM-controlled value.
#[derive(Debug, Clone)]
pub struct ToolContext {
    user_id: UserId,
    chat_id: ChatId,
    is_owner: bool,
}

impl ToolContext {
    /// Build the trusted invocation context.
    ///
    /// `owner_id` MUST be the server-configured `Config::owner_telegram_id`
    /// (the authenticated `OWNER_TELEGRAM_ID`), never a value supplied by the
    /// model, tool arguments, or an inbound update. `user_id`/`chat_id` come
    /// from the authenticated Telegram update.
    ///
    /// If no owner id is configured, `is_owner` is always `false` (fail-closed).
    pub fn new(user_id: UserId, chat_id: ChatId, owner_id: Option<i64>) -> Self {
        Self {
            is_owner: owner_id == Some(user_id.0),
            user_id,
            chat_id,
        }
    }

    /// Authenticated acting user id.
    pub fn user_id(&self) -> UserId {
        self.user_id
    }

    /// Chat the invocation originated from.
    pub fn chat_id(&self) -> ChatId {
        self.chat_id
    }

    /// Whether the acting user is the configured bot owner. Read-only; derived
    /// solely from the trusted owner id passed to [`ToolContext::new`].
    pub fn is_owner(&self) -> bool {
        self.is_owner
    }
}

/// A function the LLM may call. All tools — including owner-only shell tools —
/// implement this same interface.
#[async_trait]
pub trait Tool: Send + Sync {
    /// Stable function name exposed to the model (e.g. `shell_exec`).
    fn name(&self) -> &'static str;

    /// OpenAI/JSON-Schema function definition (`name`, `description`, `parameters`).
    fn schema(&self) -> Value;

    /// Execute the tool. Owner gating has already happened in the dispatcher
    /// before this is called for owner-only tools.
    async fn call(&self, args: Value, ctx: &ToolContext) -> anyhow::Result<String>;
}
