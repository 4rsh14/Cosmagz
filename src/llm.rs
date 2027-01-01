//! Provider-neutral LLM runtime with a real, bounded tool-calling loop.
//!
//! This is deliberately more than a single API wrapper:
//! - [`ChatProvider`] is the anti-corruption contract. [`OpenAiProvider`] is the
//!   first implementation (any OpenAI-compatible Chat Completions + tool-calling
//!   gateway). A future Gemini / self-hosted provider implements the same trait
//!   and translates the canonical [`ChatRequest`]/[`ChatResponse`] types; the
//!   tool loop, permissions and limits below do not change.
//! - [`LlmRuntime::run_turn`] builds the system+history context, advertises only
//!   the tools permitted for the caller ([`ToolDispatcher::schemas_for`]), calls
//!   the model, executes tool calls through the dispatcher — which re-checks
//!   owner permission at execution time — feeds results back, and repeats until
//!   the model returns a final answer or a bound is hit.
//!
//! The runtime is transport-testable offline via a scripted [`ChatProvider`];
//! live OpenAI-compatible calls are `VERIFICATION_REQUIRED` (need base URL/key
//! and an un-throttled network).

use std::error::Error;
use std::fmt;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

// Scripted-provider test queue and lock are test-only.
#[cfg(test)]
use std::{collections::VecDeque, sync::Mutex};

use async_trait::async_trait;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::dispatch::ToolDispatcher;
use crate::session::{ChatMessage, Role};
use crate::tools::ToolContext;

// ---------------------------------------------------------------------------
// Canonical provider-neutral types (OpenAI-shaped tool-calling interchange).
// A non-OpenAI provider maps its native schema to/from these types.
// ---------------------------------------------------------------------------

/// A single function the model may call.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FunctionCall {
    pub name: String,
    /// Arguments as a JSON-encoded string (OpenAI wire format).
    #[serde(default)]
    pub arguments: String,
}

/// One tool call requested by the model.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolCall {
    pub id: String,
    #[serde(rename = "type", default = "default_tool_type")]
    pub kind: String,
    pub function: FunctionCall,
}

fn default_tool_type() -> String {
    "function".to_owned()
}

/// Token accounting for one or across several model round-trips.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct Usage {
    #[serde(default)]
    pub prompt_tokens: u64,
    #[serde(default)]
    pub completion_tokens: u64,
    #[serde(default)]
    pub total_tokens: u64,
}

impl Usage {
    fn accumulate(&mut self, other: &Usage) {
        self.prompt_tokens += other.prompt_tokens;
        self.completion_tokens += other.completion_tokens;
        self.total_tokens += other.total_tokens;
    }
}

/// A chat message in the canonical conversation. All fields are optional on the
/// wire except `role`; skipped fields keep the OpenAI payload clean.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct WireMessage {
    pub role: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub content: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tool_calls: Option<Vec<ToolCall>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tool_call_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
}

/// One model request. `tools` are already-permitted OpenAI function schemas.
#[derive(Debug, Clone, Serialize)]
pub struct ChatRequest {
    pub model: String,
    pub messages: Vec<WireMessage>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub tools: Vec<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tool_choice: Option<String>,
    pub stream: bool,
}

/// Canonical model response: final text and/or requested tool calls.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatResponse {
    #[serde(default)]
    pub content: Option<String>,
    #[serde(default)]
    pub tool_calls: Vec<ToolCall>,
    #[serde(default)]
    pub usage: Usage,
    #[serde(default)]
    pub finish_reason: Option<String>,
}

/// Errors from a provider/transport. Retry classification drives bounded retry.
#[derive(Debug)]
pub enum LlmError {
    /// Network/timeout/transport failure (retryable).
    Transport(String),
    /// Non-2xx HTTP status. `429` and `5xx` are transient; `401/403/400/404` are not.
    Http { status: u16, body: String },
    /// Response could not be parsed / was structurally empty.
    Parse(String),
    /// Cooperative cancellation requested between iterations/tool calls.
    Cancelled,
    /// Tool-calling round budget exhausted without a final answer.
    IterationLimit(u32),
}

impl LlmError {
    /// Whether retrying the identical request could plausibly succeed.
    pub fn is_retryable(&self) -> bool {
        match self {
            LlmError::Transport(_) => true,
            LlmError::Http { status, .. } => *status == 429 || (500..600).contains(status),
            // 401/403 auth, 400/404 bad request/route, parse, cancel, limit: do not retry.
            _ => false,
        }
    }

    pub fn code(&self) -> &'static str {
        match self {
            LlmError::Transport(_) => "llm_transport",
            LlmError::Http {
                status: 400 | 422, ..
            } => "llm_bad_request",
            LlmError::Http { status: 401, .. } => "llm_auth",
            LlmError::Http { status: 403, .. } => "llm_forbidden",
            LlmError::Http { status: 404, .. } => "llm_not_found",
            LlmError::Http { status: 429, .. } => "llm_rate_limited",
            LlmError::Http { status, .. } if (500..600).contains(status) => "llm_provider_5xx",
            LlmError::Http { .. } => "llm_http_error",
            LlmError::Parse(_) => "llm_bad_response",
            LlmError::Cancelled => "llm_cancelled",
            LlmError::IterationLimit(_) => "llm_limit",
        }
    }

    pub fn user_message(&self) -> &'static str {
        match self {
            LlmError::Http { status: 404, .. } => {
                "سرویس هوش مصنوعی در حال حاضر درست تنظیم نشده (آدرس/مسیر نامعتبر). مدیر باید تنظیمات را بررسی کند."
            }
            LlmError::Http { status: 401 | 403, .. } => {
                "دسترسی به سرویس هوش مصنوعی برقرار نشد. مدیر باید تنظیمات را بررسی کند."
            }
            LlmError::Http { status: 400 | 422, .. } => {
                "در پردازش درخواست مشکلی پیش آمد. لطفاً دوباره تلاش کن."
            }
            LlmError::Http { status: 429, .. } => {
                "تعداد درخواست‌ها زیاد شده است. لطفاً کمی بعد دوباره امتحان کن."
            }
            LlmError::Transport(_) | LlmError::Http { .. } | LlmError::Parse(_) => {
                "در حال حاضر سرویس هوش مصنوعی پاسخ نمی‌دهد. لطفاً کمی بعد دوباره تلاش کن."
            }
            LlmError::Cancelled => "پردازش درخواست متوقف شد.",
            LlmError::IterationLimit(_) => "پردازش این درخواست طولانی شد. لطفاً درخواست را کوتاه‌تر بگو.",
        }
    }

    pub fn retry_after(&self) -> Option<Duration> {
        // Body/header parsing for Retry-After is not wired yet; 429/5xx still use backoff.
        None
    }
}

pub fn sanitize_endpoint_public(url: &str) -> String {
    sanitize_endpoint(url)
}

fn sanitize_endpoint(url: &str) -> String {
    match reqwest::Url::parse(url) {
        Ok(parsed) => {
            let host = parsed.host_str().unwrap_or("<invalid-host>");
            let path = parsed.path();
            format!("{host}{path}")
        }
        Err(_) => "<invalid-url>".to_owned(),
    }
}

impl fmt::Display for LlmError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            LlmError::Transport(e) => write!(f, "llm transport error: {e}"),
            LlmError::Http { status, body } => {
                write!(f, "llm http error {status}: {body}")
            }
            LlmError::Parse(e) => write!(f, "llm response parse error: {e}"),
            LlmError::Cancelled => write!(f, "llm turn cancelled"),
            LlmError::IterationLimit(n) => {
                write!(
                    f,
                    "tool-calling iteration limit ({n}) reached without a final answer"
                )
            }
        }
    }
}

impl Error for LlmError {}

/// Provider contract. Implement once per backend (OpenAI-compatible now;
/// Gemini/self-hosted later) and the tool-calling pipeline stays unchanged.
#[async_trait]
pub trait ChatProvider: Send + Sync {
    async fn complete(&self, request: &ChatRequest) -> Result<ChatResponse, LlmError>;
    fn name(&self) -> &'static str {
        "unknown"
    }
}

// ---------------------------------------------------------------------------
// OpenAI-compatible HTTP provider
// ---------------------------------------------------------------------------

/// Wire envelope for `POST {base}/chat/completions`.
#[derive(Debug, Deserialize)]
struct OpenAiCompletion {
    #[serde(default)]
    choices: Vec<OpenAiChoice>,
    #[serde(default)]
    usage: Option<Usage>,
}

#[derive(Debug, Deserialize)]
struct OpenAiChoice {
    #[serde(default)]
    message: OpenAiMessage,
    #[serde(default)]
    finish_reason: Option<String>,
}

#[derive(Debug, Default, Deserialize)]
struct OpenAiMessage {
    #[serde(default)]
    content: Option<String>,
    #[serde(default)]
    tool_calls: Option<Vec<ToolCall>>,
}

/// Sends Chat Completions over the shared reqwest client. No provider or model
/// is hardcoded: base URL, key and model come from configuration.
pub struct OpenAiProvider {
    http: reqwest::Client,
    endpoint: String,
    api_key: Option<String>,
}

impl OpenAiProvider {
    pub fn new(http: reqwest::Client, base_url: &str, api_key: Option<String>) -> Self {
        let endpoint = Self::build_endpoint(base_url).unwrap_or_else(|_| {
            // Keep construction infallible for existing callers; runtime request will fail with clear 4xx.
            base_url.trim().trim_end_matches('/').to_owned()
        });
        Self {
            http,
            endpoint,
            api_key,
        }
    }

    pub fn build_endpoint(base_url: &str) -> Result<String, String> {
        let base = base_url.trim().trim_end_matches('/');
        if base.is_empty() {
            return Err("LLM_BASE_URL is empty".to_owned());
        }
        let parsed =
            reqwest::Url::parse(base).map_err(|_| "LLM_BASE_URL is not a valid URL".to_owned())?;
        if parsed.scheme() != "http" && parsed.scheme() != "https" {
            return Err("LLM_BASE_URL must use http/https".to_owned());
        }
        if parsed.query().is_some() || parsed.fragment().is_some() {
            return Err("LLM_BASE_URL must not include query/fragment".to_owned());
        }
        let normalized = parsed.as_str().trim_end_matches('/');
        let endpoint = if normalized.ends_with("/chat/completions") {
            normalized.to_owned()
        } else {
            format!("{normalized}/chat/completions")
        };
        // Guard against accidental double-append.
        if endpoint.matches("/chat/completions").count() != 1 {
            return Err("LLM_BASE_URL produced an invalid chat completions endpoint".to_owned());
        }
        Ok(endpoint)
    }

    pub fn endpoint(&self) -> &str {
        &self.endpoint
    }
}

#[async_trait]
impl ChatProvider for OpenAiProvider {
    async fn complete(&self, request: &ChatRequest) -> Result<ChatResponse, LlmError> {
        let mut builder = self.http.post(&self.endpoint).json(request);
        // Local/self-hosted gateways may legitimately use no key; only attach
        // Authorization when one is configured. The key is never logged.
        if let Some(key) = &self.api_key {
            if !key.is_empty() {
                builder = builder.bearer_auth(key);
            }
        }

        let response = builder
            .send()
            .await
            .map_err(|e| LlmError::Transport(e.to_string()))?;

        let status = response.status().as_u16();
        if !response.status().is_success() {
            let body = response.text().await.unwrap_or_default();
            let body = truncate_chars(body, 500);
            tracing::warn!(
                status,
                endpoint = %sanitize_endpoint(&self.endpoint),
                code = %match status {
                    401 => "llm_auth",
                    403 => "llm_forbidden",
                    404 => "llm_not_found",
                    429 => "llm_rate_limited",
                    400 | 422 => "llm_bad_request",
                    s if (500..600).contains(&s) => "llm_provider_5xx",
                    _ => "llm_http_error",
                },
                "llm provider returned non-success status"
            );
            return Err(LlmError::Http { status, body });
        }

        let wire: OpenAiCompletion = response
            .json()
            .await
            .map_err(|e| LlmError::Parse(e.to_string()))?;

        let choice = wire
            .choices
            .into_iter()
            .next()
            .ok_or_else(|| LlmError::Parse("response contained no choices".to_owned()))?;

        Ok(ChatResponse {
            content: choice.message.content,
            tool_calls: choice.message.tool_calls.unwrap_or_default(),
            usage: wire.usage.unwrap_or_default(),
            finish_reason: choice.finish_reason,
        })
    }

    fn name(&self) -> &'static str {
        "openai-compatible"
    }
}

// ---------------------------------------------------------------------------
// Runtime limits, cancellation and outcome
// ---------------------------------------------------------------------------

/// Bounds for one conversational turn.
#[derive(Debug, Clone)]
pub struct LlmLimits {
    /// Maximum number of tool-calling model rounds before the turn is stopped.
    pub max_tool_iterations: u32,
    /// Retries for transient (transport/429/5xx) provider failures.
    pub max_retries: u32,
    /// Per model round-trip timeout; dropping the future also cancels the request.
    pub call_timeout: Duration,
    /// Central cap on every tool result sent back to the model.
    pub max_tool_result_chars: usize,
}

impl Default for LlmLimits {
    fn default() -> Self {
        Self {
            max_tool_iterations: 5,
            max_retries: 2,
            call_timeout: Duration::from_secs(90),
            max_tool_result_chars: 8_000,
        }
    }
}

/// Cooperative cancellation token. `cancel()` is checked between model rounds
/// and between tool calls.
///
/// shortcut: cancellation is cooperative at loop/tool boundaries; an in-flight
/// non-streaming HTTP call is cut by `call_timeout` dropping its future. Upgrade
/// to a tokio-util `CancellationToken` + `select!` if immediate mid-request
/// cancellation is needed when the Telegram runtime lands.
#[derive(Clone)]
pub struct CancelToken {
    cancelled: Arc<AtomicBool>,
}

impl CancelToken {
    pub fn new() -> Self {
        Self {
            cancelled: Arc::new(AtomicBool::new(false)),
        }
    }

    pub fn cancel(&self) {
        self.cancelled.store(true, Ordering::SeqCst);
    }

    pub fn is_cancelled(&self) -> bool {
        self.cancelled.load(Ordering::SeqCst)
    }
}

impl Default for CancelToken {
    fn default() -> Self {
        Self::new()
    }
}

/// Result of a completed turn.
#[derive(Debug, Clone)]
pub struct TurnOutcome {
    pub content: String,
    pub usage: Usage,
    pub model_calls: u32,
    pub tool_calls_executed: u32,
    pub provider: String,
    pub model: String,
    pub duration_ms: u64,
    pub transcript: Vec<WireMessage>,
}

// ---------------------------------------------------------------------------
// Runtime
// ---------------------------------------------------------------------------

/// The provider-neutral tool-calling chat service. Adapters (Telegram, web)
/// build a [`ToolContext`] from the authenticated update and call
/// [`LlmRuntime::run_turn`]; they never call tools or providers directly.
pub struct LlmRuntime {
    provider: Arc<dyn ChatProvider>,
    dispatcher: Arc<ToolDispatcher>,
    model: String,
    limits: LlmLimits,
}

impl LlmRuntime {
    pub fn new(
        provider: Arc<dyn ChatProvider>,
        dispatcher: Arc<ToolDispatcher>,
        model: String,
        limits: LlmLimits,
    ) -> Self {
        Self {
            provider,
            dispatcher,
            model,
            limits,
        }
    }

    /// Build the initial wire messages from the cached identity + hot history.
    fn build_messages(system_prompt: &str, history: &[ChatMessage]) -> Vec<WireMessage> {
        let mut messages = Vec::with_capacity(history.len() + 1);
        if !system_prompt.trim().is_empty() {
            messages.push(WireMessage {
                role: "system".to_owned(),
                content: Some(system_prompt.to_owned()),
                ..Default::default()
            });
        }

        for msg in history {
            match msg.role {
                Role::User => messages.push(WireMessage {
                    role: "user".to_owned(),
                    content: Some(msg.content.clone()),
                    ..Default::default()
                }),
                Role::Assistant => messages.push(WireMessage {
                    role: "assistant".to_owned(),
                    content: Some(msg.content.clone()),
                    ..Default::default()
                }),
                // Tool history needs tool_call_id/tool_calls which the hot
                // session does not persist yet; durable tool-thread persistence
                // arrives with the database layer. Skip rather than emit an
                // invalid role:"tool" without tool_call_id.
                Role::Tool => {}
            }
        }

        messages
    }

    fn is_cancelled(cancel: Option<&CancelToken>) -> bool {
        cancel.map(CancelToken::is_cancelled).unwrap_or(false)
    }

    /// One model round-trip with timeout + bounded retry/backoff.
    async fn complete_with_retry(
        &self,
        request: &ChatRequest,
        cancel: Option<&CancelToken>,
    ) -> Result<ChatResponse, LlmError> {
        let mut attempts = 0u32;
        loop {
            if Self::is_cancelled(cancel) {
                return Err(LlmError::Cancelled);
            }

            let timed =
                tokio::time::timeout(self.limits.call_timeout, self.provider.complete(request))
                    .await;
            let failure = match timed {
                Ok(Ok(response)) => return Ok(response),
                Ok(Err(err)) => err,
                Err(_elapsed) => LlmError::Transport("llm call timed out".to_owned()),
            };

            let can_retry = failure.is_retryable()
                && attempts < self.limits.max_retries
                && !Self::is_cancelled(cancel);

            if !can_retry {
                return Err(failure);
            }

            attempts += 1;
            // Exponential backoff with a small time-derived jitter (no rand dep).
            let base_ms = 50u64.saturating_mul(1u64 << attempts.min(5));
            let jitter_ms = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|d| u64::from(d.subsec_nanos() % 25))
                .unwrap_or(0);
            tokio::time::sleep(Duration::from_millis(base_ms + jitter_ms)).await;
        }
    }

    /// Parse arguments and dispatch one tool call. Permission is re-checked by
    /// the dispatcher at execution time; schema hiding is not the access control.
    /// Never panics on bad model output and never bypasses the dispatcher.
    async fn run_one_tool(&self, call: &ToolCall, ctx: &ToolContext) -> String {
        let raw_args = call.function.arguments.trim();
        let args: Value = if raw_args.is_empty() {
            Value::Null
        } else {
            match serde_json::from_str(raw_args) {
                Ok(value) => value,
                Err(_) => {
                    return format!(
                        "error: invalid JSON arguments for tool `{}`; expected a JSON object string.",
                        call.function.name
                    );
                }
            }
        };

        // `dispatch` enforces owner-only policy before invoking Tool::call and
        // returns an Ok(refusal) for unauthorized callers; execution errors are
        // Err and are converted into model-visible tool failures.
        match self
            .dispatcher
            .dispatch(&call.function.name, args, ctx)
            .await
        {
            Ok(result) => result,
            Err(error) => format!("tool `{}` failed: {error}", call.function.name),
        }
    }

    /// Run a full turn: model ↔ tools until a final text answer or a bound.
    pub async fn run_turn(
        &self,
        history: &[ChatMessage],
        system_prompt: &str,
        ctx: &ToolContext,
        cancel: Option<&CancelToken>,
    ) -> Result<TurnOutcome, LlmError> {
        let started = std::time::Instant::now();
        let mut messages = Self::build_messages(system_prompt, history);
        let transcript_start = messages.len();
        // Advertise only tools permitted for this caller. The dispatcher still
        // re-checks permission on every execution below.
        let tools = self.dispatcher.schemas_for(ctx);

        let mut usage = Usage::default();
        let mut model_calls = 0u32;
        let mut tool_calls_executed = 0u32;
        let mut tool_rounds = 0u32;

        loop {
            if Self::is_cancelled(cancel) {
                return Err(LlmError::Cancelled);
            }

            model_calls += 1;
            let request = ChatRequest {
                model: self.model.clone(),
                messages: messages.clone(),
                tools: tools.clone(),
                tool_choice: Some("auto".to_owned()),
                stream: false,
            };

            let response = self.complete_with_retry(&request, cancel).await?;
            usage.accumulate(&response.usage);

            let calls = response.tool_calls;
            if calls.is_empty() {
                let content = response.content.unwrap_or_default();
                messages.push(WireMessage {
                    role: "assistant".to_owned(),
                    content: Some(content.clone()),
                    ..Default::default()
                });
                return Ok(TurnOutcome {
                    content,
                    usage,
                    model_calls,
                    tool_calls_executed,
                    provider: self.provider.name().to_owned(),
                    model: self.model.clone(),
                    duration_ms: started.elapsed().as_millis() as u64,
                    transcript: messages[transcript_start..].to_vec(),
                });
            }

            tool_rounds += 1;
            if tool_rounds > self.limits.max_tool_iterations {
                return Err(LlmError::IterationLimit(self.limits.max_tool_iterations));
            }

            // Record the assistant message that requested these calls.
            messages.push(WireMessage {
                role: "assistant".to_owned(),
                content: response.content,
                tool_calls: Some(calls.clone()),
                ..Default::default()
            });

            for call in &calls {
                if Self::is_cancelled(cancel) {
                    return Err(LlmError::Cancelled);
                }

                let result = self.run_one_tool(call, ctx).await;
                let truncated = truncate_chars(result, self.limits.max_tool_result_chars);

                messages.push(WireMessage {
                    role: "tool".to_owned(),
                    tool_call_id: Some(call.id.clone()),
                    content: Some(truncated),
                    ..Default::default()
                });
                tool_calls_executed += 1;
            }
            // Next loop iteration sends the tool results back to the model.
        }
    }
}

/// Character-safe truncation with a marker.
fn truncate_chars(text: String, max_chars: usize) -> String {
    if text.chars().count() <= max_chars {
        return text;
    }
    let kept: String = text.chars().take(max_chars).collect();
    format!("{kept}\n...[truncated]...")
}

// ---------------------------------------------------------------------------
// Tests: scripted provider, no network.
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;
    use crate::session::UserId;
    use crate::tools::Tool;
    use async_trait::async_trait;
    use serde_json::json;
    use std::sync::atomic::{AtomicUsize, Ordering};

    struct MockTool {
        name: &'static str,
        calls: Arc<AtomicUsize>,
        fail: bool,
    }

    #[async_trait]
    impl Tool for MockTool {
        fn name(&self) -> &'static str {
            self.name
        }

        fn schema(&self) -> Value {
            json!({
                "type": "function",
                "function": { "name": self.name, "parameters": { "type": "object" } }
            })
        }

        async fn call(&self, _args: Value, _ctx: &ToolContext) -> anyhow::Result<String> {
            self.calls.fetch_add(1, Ordering::SeqCst);
            if self.fail {
                anyhow::bail!("boom");
            }
            Ok("ok".to_owned())
        }
    }

    /// Scripted provider: returns queued responses/errors and records requests.
    struct ScriptedProvider {
        queue: Mutex<VecDeque<Result<ChatResponse, LlmError>>>,
        requests: Mutex<Vec<ChatRequest>>,
    }

    impl ScriptedProvider {
        fn new(queue: Vec<Result<ChatResponse, LlmError>>) -> Arc<Self> {
            Arc::new(Self {
                queue: Mutex::new(queue.into_iter().collect()),
                requests: Mutex::new(Vec::new()),
            })
        }

        fn requests(&self) -> Vec<ChatRequest> {
            self.requests.lock().unwrap().clone()
        }
    }

    #[async_trait]
    impl ChatProvider for ScriptedProvider {
        async fn complete(&self, request: &ChatRequest) -> Result<ChatResponse, LlmError> {
            let popped = {
                let mut queue = self.queue.lock().unwrap();
                self.requests.lock().unwrap().push(request.clone());
                queue
                    .pop_front()
                    .unwrap_or_else(|| Err(LlmError::Transport("script exhausted".to_owned())))
            };
            popped
        }
    }

    fn usage() -> Usage {
        Usage {
            prompt_tokens: 10,
            completion_tokens: 5,
            total_tokens: 15,
        }
    }

    fn tool_call(id: &str, name: &str, arguments: &str) -> ChatResponse {
        ChatResponse {
            content: None,
            tool_calls: vec![ToolCall {
                id: id.to_owned(),
                kind: "function".to_owned(),
                function: FunctionCall {
                    name: name.to_owned(),
                    arguments: arguments.to_owned(),
                },
            }],
            usage: usage(),
            finish_reason: Some("tool_calls".to_owned()),
        }
    }

    fn final_answer(text: &str) -> ChatResponse {
        ChatResponse {
            content: Some(text.to_owned()),
            tool_calls: vec![],
            usage: usage(),
            finish_reason: Some("stop".to_owned()),
        }
    }

    fn runtime(
        provider: Arc<dyn ChatProvider>,
        dispatcher: Arc<ToolDispatcher>,
        max_iterations: u32,
    ) -> LlmRuntime {
        LlmRuntime::new(
            provider,
            dispatcher,
            "test-model".to_owned(),
            LlmLimits {
                max_tool_iterations: max_iterations,
                max_retries: 0,
                call_timeout: Duration::from_secs(5),
                max_tool_result_chars: 8_000,
            },
        )
    }

    fn ctx(acting_user: i64, owner_id: Option<i64>) -> ToolContext {
        ToolContext::new(UserId(acting_user), crate::session::ChatId(9), owner_id)
    }

    fn history() -> Vec<ChatMessage> {
        vec![ChatMessage::user(UserId(7), "hello")]
    }

    #[tokio::test]
    async fn successful_tool_call_then_final_answer() {
        let calls = Arc::new(AtomicUsize::new(0));
        let tool = Arc::new(MockTool {
            name: "echo_tool",
            calls: calls.clone(),
            fail: false,
        });
        let mut dispatcher = ToolDispatcher::new();
        dispatcher.register(tool);
        let dispatcher = Arc::new(dispatcher);

        let provider = ScriptedProvider::new(vec![
            Ok(tool_call("c1", "echo_tool", r#"{"x":1}"#)),
            Ok(final_answer("done")),
        ]);
        let rt = runtime(provider.clone(), dispatcher, 5);

        let outcome = rt
            .run_turn(&history(), "sys", &ctx(7, Some(7)), None)
            .await
            .expect("turn succeeds");

        assert_eq!(outcome.content, "done");
        assert_eq!(calls.load(Ordering::SeqCst), 1);
        assert_eq!(outcome.tool_calls_executed, 1);
        assert!(outcome.usage.total_tokens > 0, "usage accumulated");

        // The second request carries the assistant tool_calls and tool result.
        let requests = provider.requests();
        assert_eq!(requests.len(), 2);
        let tool_msg = requests[1]
            .messages
            .iter()
            .find(|m| m.role == "tool")
            .expect("tool result message present");
        assert_eq!(tool_msg.tool_call_id.as_deref(), Some("c1"));
        assert!(tool_msg.content.as_deref().unwrap_or("").contains("ok"));
    }

    #[tokio::test]
    async fn tool_execution_failure_is_fed_back_and_turn_continues() {
        let calls = Arc::new(AtomicUsize::new(0));
        let tool = Arc::new(MockTool {
            name: "flaky_tool",
            calls: calls.clone(),
            fail: true,
        });
        let mut dispatcher = ToolDispatcher::new();
        dispatcher.register(tool);
        let dispatcher = Arc::new(dispatcher);

        let provider = ScriptedProvider::new(vec![
            Ok(tool_call("c1", "flaky_tool", "{}")),
            Ok(final_answer("recovered")),
        ]);
        let rt = runtime(provider.clone(), dispatcher, 5);

        let outcome = rt
            .run_turn(&history(), "sys", &ctx(7, Some(7)), None)
            .await
            .expect("tool failure does not fail the whole turn");

        assert_eq!(outcome.content, "recovered");
        assert_eq!(calls.load(Ordering::SeqCst), 1);

        let requests = provider.requests();
        let tool_msg = requests[1]
            .messages
            .iter()
            .find(|m| m.role == "tool")
            .unwrap();
        let content = tool_msg.content.as_deref().unwrap_or("");
        assert!(content.contains("flaky_tool"), "got: {content}");
        assert!(content.contains("failed"), "got: {content}");
        assert!(content.contains("boom"), "got: {content}");
    }

    #[test]
    fn endpoint_construction_contract() {
        let cases = [
            (
                "https://api.openai.com/v1",
                "https://api.openai.com/v1/chat/completions",
            ),
            (
                "https://api.openai.com/v1/",
                "https://api.openai.com/v1/chat/completions",
            ),
            (
                "https://api.openai.com/v1/chat/completions",
                "https://api.openai.com/v1/chat/completions",
            ),
            (
                "https://api.openai.com/v1/chat/completions/",
                "https://api.openai.com/v1/chat/completions",
            ),
            (
                "http://localhost:11434/v1",
                "http://localhost:11434/v1/chat/completions",
            ),
        ];
        for (base, expected) in cases {
            let got = OpenAiProvider::build_endpoint(base).expect(base);
            assert_eq!(got, expected, "base={base}");
        }
        assert!(OpenAiProvider::build_endpoint("").is_err());
        assert!(OpenAiProvider::build_endpoint("ftp://example.com/v1").is_err());
        assert!(OpenAiProvider::build_endpoint("https://example.com/v1?x=1").is_err());
        assert!(OpenAiProvider::build_endpoint("https://example.com/v1#frag").is_err());
    }

    #[tokio::test]
    async fn provider_permanent_failure_returns_error() {
        let dispatcher = Arc::new(ToolDispatcher::new());
        let provider = ScriptedProvider::new(vec![Err(LlmError::Http {
            status: 401,
            body: "invalid api key".to_owned(),
        })]);
        let rt = runtime(provider, dispatcher, 5);

        let err = rt
            .run_turn(&history(), "sys", &ctx(7, Some(7)), None)
            .await
            .expect_err("401 is a hard error");

        match err {
            LlmError::Http { status, .. } => assert_eq!(status, 401),
            other => panic!("expected Http 401, got {other:?}"),
        }
        assert!(!LlmError::Http {
            status: 401,
            body: String::new()
        }
        .is_retryable());
    }

    #[tokio::test]
    async fn invalid_tool_arguments_are_rejected_without_dispatch() {
        let calls = Arc::new(AtomicUsize::new(0));
        let tool = Arc::new(MockTool {
            name: "echo_tool",
            calls: calls.clone(),
            fail: false,
        });
        let mut dispatcher = ToolDispatcher::new();
        dispatcher.register(tool);
        let dispatcher = Arc::new(dispatcher);

        // Model emits syntactically invalid JSON arguments.
        let provider = ScriptedProvider::new(vec![
            Ok(tool_call("c1", "echo_tool", "not-json{")),
            Ok(final_answer("ok")),
        ]);
        let rt = runtime(provider.clone(), dispatcher, 5);

        let outcome = rt
            .run_turn(&history(), "sys", &ctx(7, Some(7)), None)
            .await
            .expect("invalid call is handled, not fatal");

        assert_eq!(outcome.content, "ok");
        assert_eq!(
            calls.load(Ordering::SeqCst),
            0,
            "dispatcher/tool never runs"
        );

        let requests = provider.requests();
        let tool_msg = requests[1]
            .messages
            .iter()
            .find(|m| m.role == "tool")
            .unwrap();
        assert!(
            tool_msg
                .content
                .as_deref()
                .unwrap_or("")
                .contains("invalid JSON"),
            "got: {:?}",
            tool_msg.content
        );
    }

    #[tokio::test]
    async fn non_owner_owner_only_call_is_refused_at_execution_even_if_schema_hidden() {
        let calls = Arc::new(AtomicUsize::new(0));
        let tool = Arc::new(MockTool {
            name: "shell_exec",
            calls: calls.clone(),
            fail: false,
        });
        let mut dispatcher = ToolDispatcher::new();
        dispatcher.register(tool);
        let dispatcher = Arc::new(dispatcher);

        // Acting user 7; configured owner is 1, so 7 is NOT the owner.
        let non_owner = ctx(7, Some(1));

        let provider = ScriptedProvider::new(vec![
            // The model hallucinates/injects a shell_exec call even though the
            // schema was hidden for this non-owner.
            Ok(tool_call("c1", "shell_exec", r#"{"command":"id"}"#)),
            Ok(final_answer("refused-seen")),
        ]);
        let rt = runtime(provider.clone(), dispatcher, 5);

        let outcome = rt
            .run_turn(&history(), "sys", &non_owner, None)
            .await
            .expect("turn completes with a refusal result");

        assert_eq!(outcome.content, "refused-seen");
        assert_eq!(calls.load(Ordering::SeqCst), 0, "owner tool never executes");

        let requests = provider.requests();
        // Schema was hidden from the advertised tools...
        let advertised = serde_json::to_string(&requests[0].tools).unwrap_or_default();
        assert!(!advertised.contains("shell_exec"));
        // ...but the execution-time dispatcher gate still refused the call.
        let tool_msg = requests[1]
            .messages
            .iter()
            .find(|m| m.role == "tool")
            .unwrap();
        let content = tool_msg.content.as_deref().unwrap_or("");
        assert!(
            content.contains("Permission denied"),
            "expected permission refusal fed to model, got: {content}"
        );
    }

    #[tokio::test]
    async fn owner_owner_only_call_executes() {
        let calls = Arc::new(AtomicUsize::new(0));
        let tool = Arc::new(MockTool {
            name: "shell_exec",
            calls: calls.clone(),
            fail: false,
        });
        let mut dispatcher = ToolDispatcher::new();
        dispatcher.register(tool);
        let dispatcher = Arc::new(dispatcher);

        // Acting user 7 is the configured owner.
        let owner = ctx(7, Some(7));

        let provider = ScriptedProvider::new(vec![
            Ok(tool_call("c1", "shell_exec", r#"{"command":"echo hi"}"#)),
            Ok(final_answer("ran")),
        ]);
        let rt = runtime(provider.clone(), dispatcher, 5);

        let outcome = rt
            .run_turn(&history(), "sys", &owner, None)
            .await
            .expect("owner turn succeeds");

        assert_eq!(outcome.content, "ran");
        assert_eq!(calls.load(Ordering::SeqCst), 1);

        let requests = provider.requests();
        let advertised = serde_json::to_string(&requests[0].tools).unwrap_or_default();
        assert!(advertised.contains("shell_exec"));

        let tool_msg = requests[1]
            .messages
            .iter()
            .find(|m| m.role == "tool")
            .unwrap();
        assert!(tool_msg.content.as_deref().unwrap_or("").contains("ok"));
    }

    #[tokio::test]
    async fn iteration_cap_stops_an_endless_tool_loop() {
        let calls = Arc::new(AtomicUsize::new(0));
        let tool = Arc::new(MockTool {
            name: "echo_tool",
            calls: calls.clone(),
            fail: false,
        });
        let mut dispatcher = ToolDispatcher::new();
        dispatcher.register(tool);
        let dispatcher = Arc::new(dispatcher);

        // Provider always asks for another tool call.
        let provider = ScriptedProvider::new(vec![
            Ok(tool_call("c1", "echo_tool", "{}")),
            Ok(tool_call("c2", "echo_tool", "{}")),
            Ok(tool_call("c3", "echo_tool", "{}")),
            Ok(tool_call("c4", "echo_tool", "{}")),
        ]);
        let rt = runtime(provider, dispatcher, 2);

        let err = rt
            .run_turn(&history(), "sys", &ctx(7, Some(7)), None)
            .await
            .expect_err("iteration cap returns an error");

        match err {
            LlmError::IterationLimit(cap) => assert_eq!(cap, 2),
            other => panic!("expected IterationLimit, got {other:?}"),
        }
        // Two tool rounds executed; the third tool response hit the cap before
        // executing another batch. Bounded, never infinite.
        assert_eq!(calls.load(Ordering::SeqCst), 2);
    }

    #[tokio::test]
    async fn cancellation_before_turn_stops_all_work() {
        let dispatcher = Arc::new(ToolDispatcher::new());
        let provider = ScriptedProvider::new(vec![Ok(final_answer("should not be requested"))]);
        let rt = runtime(provider.clone(), dispatcher, 5);

        let token = CancelToken::new();
        token.cancel();

        let err = rt
            .run_turn(&history(), "sys", &ctx(7, Some(7)), Some(&token))
            .await
            .expect_err("cancelled");

        assert!(matches!(err, LlmError::Cancelled));
        assert!(provider.requests().is_empty(), "no model call after cancel");
    }
}
