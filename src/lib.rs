//! Cosmags (کسمگز) — Telegram AI chatbot.
//!
//! Crate root and composition root: configuration, the once-loaded cached
//! identity, the process-wide shared HTTP client, the per-chat hot session
//! store, the rate limiter + tool-dispatcher + LLM-runtime wiring, the live
//! health/readiness server, and graceful shutdown. The Telegram adapter,
//! PostgreSQL persistence, the multimodal pipeline, and the scheduler attach
//! in their own modules and receive the shared [`AppState`].

pub mod config;
pub mod db;
pub mod dispatch;
pub mod health;
pub mod http;
pub mod identity;
pub mod llm;
pub mod ratelimit;
pub mod session;
pub mod shell;
pub mod telegram;
pub mod tools;

pub use config::Config;
pub use identity::Identity;
pub use session::{ChatId, SessionStore, TokenUsage, UserId, UserSession};

use anyhow::Context;
use std::sync::Arc;
use std::time::Duration;

use crate::db::{Database, PersistenceService};
use crate::dispatch::ToolDispatcher;
use crate::health::HealthState;
use crate::llm::{ChatProvider, LlmLimits, LlmRuntime, OpenAiProvider};
use crate::ratelimit::RateLimiter;
use crate::shell::ShellExecTool;

/// Shared application state, cloned into every adapter (Telegram, LLM, jobs).
///
/// All fields are cheap to clone (`Arc`-backed; [`reqwest::Client`] shares an
/// internal connection pool). The session store is keyed only by chat id —
/// there is deliberately no global "current user".
#[derive(Clone)]
pub struct AppState {
    pub config: Arc<Config>,
    pub identity: Arc<Identity>,
    pub http: reqwest::Client,
    pub sessions: SessionStore,
    /// Owner-gated tool registry/dispatcher shared by the LLM tool loop.
    pub tools: Arc<ToolDispatcher>,
    /// Provider-neutral tool-calling chat runtime (OpenAI-compatible provider).
    pub llm: Arc<LlmRuntime>,
    /// Per-user inbound rate limiter (also swept by a background task).
    pub ratelimit: RateLimiter,
    /// Live subsystem connectivity read by the readiness probe.
    pub health: Arc<HealthState>,
    /// Connected, migrated PostgreSQL handle (None when DB is not configured/reachable).
    pub db: Option<Database>,
    /// Durable persistence service over the same pool.
    pub persistence: Option<Arc<PersistenceService>>,
}

/// Boot the core: environment, logging, the cached identity, the shared HTTP
/// client, the session/rate-limit background tasks, the tool dispatcher, the
/// LLM runtime, and the health server.
///
/// `/health` (liveness) and `/ready` (readiness) start immediately for
/// Render/degraded mode; readiness stays 503 until the Telegram and database
/// adapters actually connect. Telegram long-polling, the DB pool and the
/// scheduler attach in later increments. The process waits for a shutdown
/// signal so it runs under a supervisor.
pub async fn run() -> anyhow::Result<()> {
    let _ = dotenvy::dotenv();

    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info,cosmags=debug")),
        )
        .init();

    let config = Arc::new(Config::from_env().context("load configuration from environment")?);
    let identity = Arc::new(Identity::load("soul.md").context("load cached identity (soul.md)")?);

    // Exactly one HTTP client for the whole process (LLM + Telegram downloads).
    let http = http::shared_client().context("build shared http client")?;

    let sessions = SessionStore::new(config.session_ttl, config.session_history_limit);
    // Production eviction cadence: every 60s.
    sessions.spawn_eviction_task(Duration::from_secs(60));

    // Per-user rate limiter with an idle-window sweep so its map stays bounded.
    let ratelimit = RateLimiter::new(config.rate_limit_per_min);
    ratelimit.spawn_cleanup_task(Duration::from_secs(60));

    // Tool platform: register concrete tools. Owner gating and schema filtering
    // live in the dispatcher; the LLM only ever sees registered, permitted tools.
    let mut dispatcher = ToolDispatcher::new();
    dispatcher.register(Arc::new(ShellExecTool));
    let tools = Arc::new(dispatcher);

    // LLM runtime: one OpenAI-compatible provider over the shared HTTP client,
    // bound to the same dispatcher so every tool call passes execution-time
    // permission re-check (schema hiding is not the access control).
    let llm_provider: Arc<dyn ChatProvider> = Arc::new(OpenAiProvider::new(
        http.clone(),
        &config.llm_base_url,
        config.llm_api_key.clone(),
    ));
    let llm = Arc::new(LlmRuntime::new(
        llm_provider,
        tools.clone(),
        config.llm_model.clone(),
        LlmLimits {
            max_tool_iterations: config.llm_max_iterations,
            ..LlmLimits::default()
        },
    ));

    // Live connectivity flags, flipped by the Telegram/DB runtimes on connect.
    let health = Arc::new(HealthState::default());

    // PostgreSQL: connect + migrate when configured; degrade readiness on failure.
    let (db, persistence) = match config.database_url.as_deref() {
        None => {
            tracing::warn!("DATABASE_URL is not set; persistence disabled (readiness degraded)");
            (None, None)
        }
        Some(url) => match crate::config::validate_database_url(url) {
            Err(message) => {
                tracing::warn!(error = %message, "invalid DATABASE_URL; persistence disabled (readiness degraded)");
                (None, None)
            }
            Ok(()) => {
                match Database::connect(url, config.db_max_connections, config.db_connect_timeout)
                    .await
                {
                    Ok(database) => {
                        health.set_db(true);
                        let svc = Arc::new(PersistenceService::new(database.pool().clone()));
                        tracing::info!("postgres connected and migrations applied");
                        // Background readiness probe.
                        let probe_db = database.clone();
                        let probe_health = health.clone();
                        tokio::spawn(async move {
                            let mut ticker = tokio::time::interval(Duration::from_secs(30));
                            let _ = ticker.tick().await;
                            loop {
                                let _ = ticker.tick().await;
                                probe_health.set_db(probe_db.ping().await);
                            }
                        });
                        (Some(database), Some(svc))
                    }
                    Err(error) => {
                        tracing::error!(error = %error, "database connect/migrate failed; readiness degraded");
                        (None, None)
                    }
                }
            }
        },
    };

    let state = AppState {
        config,
        identity,
        http,
        sessions,
        tools,
        llm,
        ratelimit,
        health,
        db,
        persistence,
    };

    let llm_endpoint = crate::llm::OpenAiProvider::build_endpoint(&state.config.llm_base_url)
        .map(|e| crate::llm::sanitize_endpoint_public(&e))
        .unwrap_or_else(|_| "<invalid-llm-base-url>".to_owned());
    tracing::info!(
        bot = %state.identity.english_name,
        ttl_secs = state.config.session_ttl.as_secs(),
        history_limit = state.config.session_history_limit,
        owner_configured = state.config.owner_telegram_id.is_some(),
        llm_model = %state.config.llm_model,
        llm_endpoint = %llm_endpoint,
        tool_iterations = state.config.llm_max_iterations,
        "cosmags core ready"
    );

    // Render / load-balancer health + readiness endpoint. Started before any
    // polling task; missing/placeholder secrets or disconnected adapters make
    // /ready return 503 while /health liveness still returns 200.
    let health_port = state.config.port.unwrap_or(10000);
    health::spawn(health_port, state.config.clone(), state.health.clone());
    tracing::info!(
        port = health_port,
        missing_env = ?health::missing_env(state.config.as_ref()),
        "startup: health runtime ready (/health liveness, /ready readiness; degraded until telegram+db connect)"
    );

    // Telegram long-poll runtime (optional; requires bot token).
    let (shutdown_tx, shutdown_rx) = tokio::sync::watch::channel(false);
    let mut telegram_task = None;
    if let Some(token) = state.config.telegram_bot_token.clone() {
        let client = crate::telegram::client::TelegramClient::new(state.http.clone(), &token);
        match client.get_me().await {
            Ok(me) => {
                let username = me.username.clone();
                state.health.set_telegram(true);
                tracing::info!(bot_username = ?username, "telegram getMe ok");
                let bot_user_id = Some(me.id);
                let runtime = std::sync::Arc::new(crate::telegram::service::TelegramRuntime::new(
                    client,
                    state.clone(),
                    username,
                    bot_user_id,
                ));
                let rx = shutdown_rx.clone();
                let health = state.health.clone();
                telegram_task = Some(tokio::spawn(async move {
                    runtime.run(rx).await;
                    health.set_telegram(false);
                }));
            }
            Err(error) => {
                tracing::error!(error = %error, "telegram getMe failed; telegram runtime not started");
                state.health.set_telegram(false);
            }
        }
    } else {
        tracing::warn!("TELEGRAM_BOT_TOKEN is not set; telegram runtime disabled");
    }

    tokio::signal::ctrl_c().await.ok();
    tracing::info!("shutdown signal received; exiting");
    let _ = shutdown_tx.send(true);
    state.health.set_telegram(false);
    if let Some(task) = telegram_task {
        let _ = task.await;
    }
    if let Some(database) = state.db.as_ref() {
        let pool = database.pool().clone();
        let _ = pool.close().await;
    }
    Ok(())
}
