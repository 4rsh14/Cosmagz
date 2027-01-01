//! Tool dispatch with owner-only gating enforced before any tool runs.
//!
//! This is the single choke point the LLM tool-calling layer goes through.
//! Owner-only tools are refused for non-owners and logged **without** calling
//! [`Tool::call`], so the model cannot bypass the gate through prompt
//! injection or crafted arguments. Tools themselves also fail closed, but the
//! dispatcher is the primary enforcement point.

use std::collections::HashMap;
use std::sync::Arc;

use serde_json::Value;
use tracing::warn;

use crate::tools::{Tool, ToolContext};

/// Tool names restricted to the bot owner (`OWNER_TELEGRAM_ID`).
pub const OWNER_ONLY_TOOLS: &[&str] = &["shell_exec", "system_stats", "update_system"];

/// Registry of callable tools plus the owner-gating dispatch decision.
pub struct ToolDispatcher {
    tools: HashMap<&'static str, Arc<dyn Tool>>,
}

impl Default for ToolDispatcher {
    fn default() -> Self {
        Self::new()
    }
}

impl ToolDispatcher {
    pub fn new() -> Self {
        Self {
            tools: HashMap::new(),
        }
    }

    /// Register a tool implementation. The key is [`Tool::name`].
    pub fn register(&mut self, tool: Arc<dyn Tool>) {
        self.tools.insert(tool.name(), tool);
    }

    /// Whether `name` is restricted to the owner.
    pub fn is_owner_only(name: &str) -> bool {
        OWNER_ONLY_TOOLS.contains(&name)
    }

    /// JSON-Schema definitions of the tools visible to `ctx`.
    ///
    /// Only actually-registered tools are advertised; names that exist solely
    /// in the owner-only reservation list are never sent to the model.
    /// Owner-only tools are omitted entirely for non-owners so the LLM cannot
    /// attempt them. This builds the `tools` array for a Chat Completions
    /// request and is the registry-to-LLM discovery seam.
    pub fn schemas_for(&self, ctx: &ToolContext) -> Vec<Value> {
        self.tools
            .values()
            .filter(|tool| {
                if Self::is_owner_only(tool.name()) {
                    ctx.is_owner()
                } else {
                    true
                }
            })
            .map(|tool| tool.schema())
            .collect()
    }

    /// Dispatch one tool call.
    ///
    /// Owner-only tools requested by a non-owner return a refusal string and
    /// emit a warning log; the underlying tool is never looked up or invoked.
    pub async fn dispatch(
        &self,
        name: &str,
        args: Value,
        ctx: &ToolContext,
    ) -> anyhow::Result<String> {
        if Self::is_owner_only(name) && !ctx.is_owner() {
            // Security audit trail. `tool.call()` is deliberately unreachable
            // on this branch, so no side effects can run for a non-owner.
            warn!(
                tool = name,
                user_id = ctx.user_id().0,
                chat_id = ctx.chat_id().0,
                "refused owner-only tool for non-owner; tool was not invoked"
            );
            return Ok(format!(
                "Permission denied: `{name}` is restricted to the bot owner."
            ));
        }

        let tool = self
            .tools
            .get(name)
            .ok_or_else(|| anyhow::anyhow!("unknown or unavailable tool: {name}"))?;

        tool.call(args, ctx).await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::session::{ChatId, UserId};
    use async_trait::async_trait;
    use std::sync::atomic::{AtomicUsize, Ordering};

    /// Mock tool that records how many times `call` actually ran.
    struct MockTool {
        name: &'static str,
        calls: Arc<AtomicUsize>,
    }

    #[async_trait]
    impl Tool for MockTool {
        fn name(&self) -> &'static str {
            self.name
        }

        fn schema(&self) -> Value {
            serde_json::json!({ "type": "function" })
        }

        async fn call(&self, _args: Value, _ctx: &ToolContext) -> anyhow::Result<String> {
            self.calls.fetch_add(1, Ordering::SeqCst);
            Ok("ok".to_string())
        }
    }

    fn ctx(acting_user: i64, owner_id: Option<i64>) -> ToolContext {
        ToolContext::new(UserId(acting_user), ChatId(9), owner_id)
    }

    #[tokio::test]
    async fn non_owner_is_refused_and_owner_tool_is_never_invoked() {
        let calls = Arc::new(AtomicUsize::new(0));
        let mock: Arc<dyn Tool> = Arc::new(MockTool {
            name: "shell_exec",
            calls: calls.clone(),
        });

        let mut dispatcher = ToolDispatcher::new();
        dispatcher.register(mock);

        // Owner is user 1; the acting user is 7. is_owner must be false.
        let context = ctx(7, Some(1));
        assert!(!context.is_owner());

        let result = dispatcher
            .dispatch(
                "shell_exec",
                serde_json::json!({ "command": "id" }),
                &context,
            )
            .await
            .expect("dispatch returns Ok(refusal)");

        assert!(
            result.contains("restricted to the bot owner"),
            "expected refusal text, got: {result}"
        );
        // The acceptance criterion: the tool implementation did not run.
        assert_eq!(
            calls.load(Ordering::SeqCst),
            0,
            "tool.call() must not run for a non-owner"
        );
    }

    #[tokio::test]
    async fn owner_is_allowed_and_tool_is_invoked() {
        let calls = Arc::new(AtomicUsize::new(0));
        let mock: Arc<dyn Tool> = Arc::new(MockTool {
            name: "shell_exec",
            calls: calls.clone(),
        });

        let mut dispatcher = ToolDispatcher::new();
        dispatcher.register(mock);

        // Acting user 7 is the configured owner.
        let context = ctx(7, Some(7));
        assert!(context.is_owner());

        let result = dispatcher
            .dispatch(
                "shell_exec",
                serde_json::json!({ "command": "echo hi" }),
                &context,
            )
            .await
            .expect("owner dispatch succeeds");

        assert_eq!(result, "ok");
        assert_eq!(calls.load(Ordering::SeqCst), 1);
    }

    #[tokio::test]
    async fn no_configured_owner_fails_closed() {
        let calls = Arc::new(AtomicUsize::new(0));
        let mock: Arc<dyn Tool> = Arc::new(MockTool {
            name: "shell_exec",
            calls: calls.clone(),
        });

        let mut dispatcher = ToolDispatcher::new();
        dispatcher.register(mock);

        // OWNER_TELEGRAM_ID unset: nobody is owner, so owner-only tools refuse.
        let context = ctx(7, None);
        assert!(!context.is_owner());

        let result = dispatcher
            .dispatch("shell_exec", Value::Null, &context)
            .await
            .unwrap();

        assert!(result.contains("restricted to the bot owner"));
        assert_eq!(calls.load(Ordering::SeqCst), 0);
    }

    #[tokio::test]
    async fn unknown_tool_is_an_error() {
        let dispatcher = ToolDispatcher::new();
        let context = ctx(7, Some(7));
        let result = dispatcher
            .dispatch("does_not_exist", Value::Null, &context)
            .await;
        assert!(result.is_err());
    }

    #[tokio::test]
    async fn placeholder_zero_owner_denies_every_user_and_never_invokes() {
        // OWNER_TELEGRAM_ID=0 / invalid normalizes to "no owner" (None).
        let owner_id = crate::config::normalize_owner_id(Some("0"));
        assert_eq!(owner_id, None);

        let calls = Arc::new(AtomicUsize::new(0));
        let mock: Arc<dyn Tool> = Arc::new(MockTool {
            name: "shell_exec",
            calls: calls.clone(),
        });
        let mut dispatcher = ToolDispatcher::new();
        dispatcher.register(mock);

        // No matter which user id acts, fail closed and never run the tool.
        for acting_user in [7_i64, 12345, 999] {
            let context = ToolContext::new(UserId(acting_user), ChatId(9), owner_id);
            assert!(!context.is_owner(), "user {acting_user} must not be owner");

            let reply = dispatcher
                .dispatch(
                    "shell_exec",
                    serde_json::json!({ "command": "id" }),
                    &context,
                )
                .await
                .expect("refusal is returned as an Ok message");

            assert!(
                reply.contains("restricted to the bot owner"),
                "expected owner-only refusal for user {acting_user}, got: {reply}"
            );
        }

        assert_eq!(
            calls.load(Ordering::SeqCst),
            0,
            "owner-only tool must never be invoked when OWNER_TELEGRAM_ID is 0/unset"
        );
    }

    #[tokio::test]
    async fn real_owner_id_gates_to_matching_user_only() {
        let owner_id = crate::config::normalize_owner_id(Some("12345"));
        assert_eq!(owner_id, Some(12345));

        let calls = Arc::new(AtomicUsize::new(0));
        let mock: Arc<dyn Tool> = Arc::new(MockTool {
            name: "shell_exec",
            calls: calls.clone(),
        });
        let mut dispatcher = ToolDispatcher::new();
        dispatcher.register(mock);

        // The configured owner (12345) is allowed and the tool runs once.
        let owner_ctx = ToolContext::new(UserId(12345), ChatId(9), owner_id);
        assert!(owner_ctx.is_owner());
        let owner_reply = dispatcher
            .dispatch(
                "shell_exec",
                serde_json::json!({ "command": "echo ok" }),
                &owner_ctx,
            )
            .await
            .expect("owner dispatch succeeds");
        assert_eq!(owner_reply, "ok");
        assert_eq!(calls.load(Ordering::SeqCst), 1);

        // A different user (999) is refused and adds no invocation.
        let other_ctx = ToolContext::new(UserId(999), ChatId(9), owner_id);
        assert!(!other_ctx.is_owner());
        let other_reply = dispatcher
            .dispatch(
                "shell_exec",
                serde_json::json!({ "command": "id" }),
                &other_ctx,
            )
            .await
            .expect("refusal is returned as an Ok message");
        assert!(other_reply.contains("restricted to the bot owner"));

        // Still exactly one call (the owner's); the non-owner never invoked it.
        assert_eq!(calls.load(Ordering::SeqCst), 1);
    }

    #[tokio::test]
    async fn schemas_for_filters_owner_only_tools_for_non_owners() {
        let public = Arc::new(MockTool {
            name: "web_search",
            calls: Arc::new(AtomicUsize::new(0)),
        });
        let owner_tool = Arc::new(MockTool {
            name: "shell_exec",
            calls: Arc::new(AtomicUsize::new(0)),
        });

        let mut dispatcher = ToolDispatcher::new();
        dispatcher.register(public);
        dispatcher.register(owner_tool);

        // Non-owner: the owner-only tool schema is not even advertised.
        let non_owner = ctx(7, Some(1));
        assert_eq!(dispatcher.schemas_for(&non_owner).len(), 1);

        // Owner: both the public and the owner-only tool are advertised.
        let owner_context = ctx(7, Some(7));
        assert_eq!(dispatcher.schemas_for(&owner_context).len(), 2);
    }
}
