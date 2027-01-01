use std::sync::Arc;
use std::time::Duration;

use anyhow::Result;
use async_trait::async_trait;
use tokio::sync::watch;
use tracing::{error, info, warn};

use super::client::{retry_after, TelegramClient};
use super::dedup::{next_offset_from_batch, UpdateInbox};
use super::processor::UpdateProcessor;
use super::trigger::{should_respond, TriggerConfig, TriggerInput};
use super::types::{ApiMessage, ApiUpdate, InboundMessage, SendMessageRequest};
use crate::db::TurnPersistence;
use crate::session::{ChatId, ChatMessage, UserId};
use crate::tools::ToolContext;
use crate::AppState;

pub struct TelegramRuntime {
    client: TelegramClient,
    state: AppState,
    trigger: TriggerConfig,
    inbox: Option<UpdateInbox>,
    bot_user_id: Option<i64>,
    lease_secs: i64,
    max_attempts: i32,
}

impl TelegramRuntime {
    pub fn new(
        client: TelegramClient,
        state: AppState,
        bot_username: Option<String>,
        bot_user_id: Option<i64>,
    ) -> Self {
        let inbox = state
            .db
            .as_ref()
            .map(|db| UpdateInbox::new(db.pool().clone()));
        let trigger = TriggerConfig::new(
            bot_username,
            vec!["کسمگز".into(), "cosmags".into(), "cosmag".into()],
        );
        Self {
            client,
            state,
            trigger,
            inbox,
            bot_user_id,
            lease_secs: 60,
            max_attempts: 5,
        }
    }

    pub async fn run(self: Arc<Self>, mut shutdown: watch::Receiver<bool>) {
        // Single-poller guard (cross-process best-effort via Postgres advisory lock).
        let poller_lock_key: i64 = 0x7465_6c65_6772_616d; // "telegram"
        let mut lock_held = false;
        if let Some(inbox) = &self.inbox {
            match inbox.try_acquire_poller_lock(poller_lock_key).await {
                Ok(true) => {
                    lock_held = true;
                    info!("telegram poller advisory lock acquired");
                }
                Ok(false) => {
                    warn!("telegram poller lock not acquired; another poller is active, exiting poll loop");
                    return;
                }
                Err(err) => {
                    warn!(error = %err, "failed to acquire telegram poller lock; continuing in single-process mode");
                }
            }
        }

        let mut offset: Option<i64> = if let Some(inbox) = &self.inbox {
            match inbox.load_offset("telegram").await {
                Ok(v) => v,
                Err(err) => {
                    warn!(error = %err, "failed to load persisted telegram offset; starting from None");
                    None
                }
            }
        } else {
            None
        };
        let mut backoff = Duration::from_secs(1);
        loop {
            if *shutdown.borrow() {
                break;
            }
            let poll = tokio::select! {
                _ = shutdown.changed() => break,
                r = self.client.get_updates(offset, 25) => r,
            };
            let updates = match poll {
                Ok(u) => {
                    self.state.health.set_telegram(true);
                    backoff = Duration::from_secs(1);
                    u
                }
                Err(err) => {
                    self.state.health.set_telegram(false);
                    if let Some(wait) = retry_after(&err) {
                        warn!(error = %err, retry_after = ?wait, "telegram getUpdates rate limited");
                        tokio::select! { _ = shutdown.changed() => break, _ = tokio::time::sleep(wait) => {} }
                    } else {
                        warn!(error = %err, backoff = ?backoff, "telegram getUpdates failed");
                        tokio::select! { _ = shutdown.changed() => break, _ = tokio::time::sleep(backoff) => {} }
                        backoff = (backoff * 2).min(Duration::from_secs(30));
                    }
                    continue;
                }
            };

            if updates.is_empty() {
                continue;
            }

            let ids: Vec<i64> = updates.iter().map(|u| u.update_id).collect();
            let next_offset = next_offset_from_batch(&ids);

            if let (Some(inbox), Some(next_offset)) = (&self.inbox, next_offset) {
                let mut batch: Vec<(i64, serde_json::Value)> = Vec::with_capacity(updates.len());
                for update in &updates {
                    let payload = serde_json::to_value(update).unwrap_or(serde_json::json!({}));
                    batch.push((update.update_id, payload));
                }
                if let Err(err) = inbox
                    .persist_batch_and_offset("telegram", &batch, next_offset)
                    .await
                {
                    error!(error = %err, "failed to persist telegram batch+offset; offset not advanced");
                    // do not advance offset; next poll may redeliver same batch
                    tokio::select! { _ = shutdown.changed() => break, _ = tokio::time::sleep(Duration::from_secs(1)) => {} }
                    continue;
                }
                offset = Some(next_offset);
                if let Err(err) = self.drain_inbox().await {
                    error!(error = %err, "failed while draining telegram inbox");
                }
            } else {
                // No DB: process inline (best-effort, no durable dedup/offset).
                for update in updates {
                    offset = Some(update.update_id + 1);
                    if let Err(err) = self.process_update(update).await {
                        error!(error = %err, "update handling failed");
                    }
                }
            }
        }
        if lock_held {
            if let Some(inbox) = &self.inbox {
                let _ = inbox.release_poller_lock(0x7465_6c65_6772_616d).await;
            }
        }
        info!("telegram runtime stopped");
    }

    async fn drain_inbox(&self) -> Result<()> {
        let Some(inbox) = &self.inbox else {
            return Ok(());
        };
        loop {
            let Some(claimed) = inbox
                .claim_next("telegram", self.lease_secs, self.max_attempts)
                .await?
            else {
                break;
            };
            let update: ApiUpdate = match serde_json::from_value(claimed.payload.clone()) {
                Ok(v) => v,
                Err(err) => {
                    let _ = inbox
                        .mark_failed(
                            "telegram",
                            claimed.update_id,
                            claimed.attempts,
                            self.max_attempts,
                            &format!("invalid payload: {err}"),
                        )
                        .await?;
                    continue;
                }
            };
            let result = UpdateProcessor::process(self, update).await;
            match result {
                Ok(()) => inbox.mark_completed("telegram", claimed.update_id).await?,
                Err(err) => {
                    let decision = inbox
                        .mark_failed(
                            "telegram",
                            claimed.update_id,
                            claimed.attempts,
                            self.max_attempts,
                            &err.to_string(),
                        )
                        .await?;
                    let _ = decision;
                }
            }
        }
        Ok(())
    }

    async fn process_update(&self, update: ApiUpdate) -> Result<()> {
        self.process_update_inner(&update).await
    }

    async fn process_update_inner(&self, update: &ApiUpdate) -> Result<()> {
        if let Some(msg) = update.message.as_ref().or(update.edited_message.as_ref()) {
            if let Some(inbound) = self.to_inbound(update.update_id, msg) {
                return self.handle_message(inbound).await;
            }
        }
        if let Some(cb) = &update.callback_query {
            // Acknowledge callback to avoid stuck UI; full callback routing is future work.
            let _ = self.client.answer_callback_query(&cb.id, None).await;
            return Ok(());
        }
        // Unknown/unsupported updates are acknowledged by durable claim+completion.
        Ok(())
    }

    fn to_inbound(&self, update_id: i64, msg: &ApiMessage) -> Option<InboundMessage> {
        let text = msg.text.clone()?;
        let reply_to_bot = msg
            .reply_to_message
            .as_ref()
            .and_then(|m| m.from.as_ref())
            .map(|u| u.is_bot)
            .unwrap_or(false);
        let from = msg.from.as_ref();
        Some(InboundMessage {
            update_id,
            message_id: msg.message_id,
            chat_id: msg.chat.id,
            chat_type: msg.chat.kind.clone(),
            chat_title: msg.chat.title.clone(),
            from_id: from.map(|u| u.id),
            from_username: from.and_then(|u| u.username.clone()),
            from_first_name: from.map(|u| u.first_name.clone()),
            from_last_name: from.and_then(|u| u.last_name.clone()),
            text,
            reply_to_bot,
            date: msg.date,
            entities: msg.entities.clone(),
        })
    }

    async fn handle_message(&self, inbound: InboundMessage) -> Result<()> {
        let Some(reason) = should_respond(
            &TriggerInput {
                chat_type: &inbound.chat_type,
                text: &inbound.text,
                reply_to_bot: inbound.reply_to_bot,
                bot_user_id: self.bot_user_id,
                entities: &inbound.entities,
            },
            &self.trigger,
        ) else {
            return Ok(());
        };
        let _ = reason;
        let from_id = inbound.from_id.unwrap_or(inbound.chat_id);
        let chat = ChatId(inbound.chat_id);
        let user = UserId(from_id);

        // Built-in commands (no LLM, no rate-limit burn).
        if let Some((cmd, _rest)) = parse_command(&inbound.text) {
            match cmd.as_str() {
                "start" => {
                    self.client
                        .send_message_chunked(&SendMessageRequest {
                            chat_id: inbound.chat_id,
                            text: "سلام! من کسمگز هستم.\n\n- در چت خصوصی مستقیم پیام بده.\n- در گروه با /ask یا منشن/ریپلای سوال بپرس.\n- /help راهنما\n- /reset پاک کردن حافظه کوتاه‌مدت این چت",
                            reply_to_message_id: Some(inbound.message_id),
                            parse_mode: None,
                            allow_sending_without_reply: Some(true),
                        })
                        .await?;
                    return Ok(());
                }
                "help" => {
                    self.client
                        .send_message_chunked(&SendMessageRequest {
                            chat_id: inbound.chat_id,
                            text: "راهنما:\n/start شروع\n/help همین راهنما\n/reset پاک کردن حافظه کوتاه‌مدت این چت\n/ask <سوال> پرسیدن سوال (مخصوص گروه)\n\nدر گروه: من را منشن کن، روی پیامم ریپلای کن، یا از /ask استفاده کن.",
                            reply_to_message_id: Some(inbound.message_id),
                            parse_mode: None,
                            allow_sending_without_reply: Some(true),
                        })
                        .await?;
                    return Ok(());
                }
                "reset" => {
                    let cleared = self.state.sessions.reset(chat).await;
                    let msg = if cleared {
                        "حافظه کوتاه‌مدت این چت پاک شد."
                    } else {
                        "حافظه این چت از قبل خالی بود."
                    };
                    self.client
                        .send_message_chunked(&SendMessageRequest {
                            chat_id: inbound.chat_id,
                            text: msg,
                            reply_to_message_id: Some(inbound.message_id),
                            parse_mode: None,
                            allow_sending_without_reply: Some(true),
                        })
                        .await?;
                    return Ok(());
                }
                "ask" => { /* fall through to normal LLM path */ }
                _ => { /* unknown command: fall through if it was triggered */ }
            }
        }

        // Per-user anti-spam.
        if !self.state.ratelimit.check(user).await {
            let _ = self
                .client
                .send_message_chunked(&SendMessageRequest {
                    chat_id: inbound.chat_id,
                    text: "Rate limit exceeded. Please wait a moment.",
                    reply_to_message_id: Some(inbound.message_id),
                    parse_mode: None,
                    allow_sending_without_reply: Some(true),
                })
                .await;
            return Ok(());
        }

        let _ = self
            .client
            .send_chat_action(inbound.chat_id, "typing")
            .await;

        // Persist user/chat/conversation/message when DB is available.
        let mut conversation_id: Option<i64> = None;
        let mut sender_db_id: Option<i64> = None;
        if let Some(persistence) = &self.state.persistence {
            let db_user = persistence
                .upsert_telegram_user(
                    from_id,
                    inbound.from_username.as_deref(),
                    inbound.from_first_name.as_deref(),
                )
                .await?;
            sender_db_id = Some(db_user.id);
            let group_db_id = if inbound.chat_type != "private" {
                let g = persistence
                    .upsert_telegram_group(
                        inbound.chat_id,
                        inbound.chat_title.as_deref(),
                        &inbound.chat_type,
                    )
                    .await?;
                Some(g.id)
            } else {
                None
            };
            let conv = persistence
                .find_or_create_conversation(
                    "telegram",
                    &inbound.chat_id.to_string(),
                    Some(db_user.id),
                    group_db_id,
                )
                .await?;
            let is_new = persistence
                .record_inbound_user(
                    conv.id,
                    Some(inbound.message_id),
                    Some(db_user.id),
                    &inbound.text,
                )
                .await?;
            if !is_new {
                // Duplicate replay: skip only if an assistant reply already exists after this user text.
                let recent = persistence
                    .messages
                    .recent_text_history(conv.id, 8)
                    .await
                    .unwrap_or_default();
                let has_user = recent
                    .iter()
                    .any(|m| m.role == "user" && m.content == inbound.text);
                let already_replied = has_user
                    && recent.iter().rev().any(|m| {
                        m.role == "assistant"
                            && recent
                                .iter()
                                .any(|u| u.role == "user" && u.content == inbound.text)
                    });
                if already_replied {
                    return Ok(());
                }
                warn!(
                    chat_id = inbound.chat_id,
                    update_id = inbound.update_id,
                    "duplicate inbound replay without completed assistant reply; reprocessing"
                );
                // Fall through to regenerate/send (avoids dropped replies after send failure).
            }
            conversation_id = Some(conv.id);
            // Hydrate only when session is empty. Avoid duplicating the just-inserted inbound row.
            if self.state.sessions.history(chat).await.is_empty() {
                let _ = persistence
                    .hydrate_session(
                        conv.id,
                        chat,
                        &self.state.sessions,
                        self.state.config.session_history_limit as i64,
                    )
                    .await;
            }
        }

        // Hot session: append only when not already present (handles hydration/replay).
        let already_in_session = {
            let hist = self.state.sessions.history(chat).await;
            matches!(
                hist.last(),
                Some(m)
                    if m.role == crate::session::Role::User
                        && m.user_id == Some(user)
                        && m.content == inbound.text
            )
        };
        if !already_in_session {
            self.state
                .sessions
                .record_user(chat, user, inbound.text.clone())
                .await;
        }

        let ctx = ToolContext::new(user, chat, self.state.config.owner_telegram_id);
        let system_prompt = self.state.identity.system_prompt();
        let history = self.state.sessions.history(chat).await;
        let outcome = match self
            .state
            .llm
            .run_turn(&history, system_prompt, &ctx, None)
            .await
        {
            Ok(outcome) => outcome,
            Err(err) => {
                let code = err.code();
                let user_text = err.user_message();
                let retryable = err.is_retryable();
                tracing::error!(
                    error = %err,
                    code,
                    retryable,
                    chat_id = inbound.chat_id,
                    update_id = inbound.update_id,
                    "llm turn failed"
                );
                // Notify user (best-effort). Delivery failure is logged but must NOT rerun the LLM.
                if let Err(send_err) = self
                    .client
                    .send_message_chunked(&SendMessageRequest {
                        chat_id: inbound.chat_id,
                        text: user_text,
                        reply_to_message_id: Some(inbound.message_id),
                        parse_mode: None,
                        allow_sending_without_reply: Some(true),
                    })
                    .await
                {
                    tracing::warn!(
                        error = %send_err,
                        chat_id = inbound.chat_id,
                        update_id = inbound.update_id,
                        "failed to deliver llm error notification to user"
                    );
                }
                // Non-retryable config/auth/request errors: notify once, do not retry-loop.
                if retryable {
                    return Err(anyhow::anyhow!(err));
                }
                return Ok(());
            }
        };

        let reply = if outcome.content.trim().is_empty() {
            "(no response)".to_owned()
        } else {
            outcome.content.clone()
        };
        // Deliver (direct for now; durable outbox is next checkpoint).
        self.client
            .send_message_chunked(&SendMessageRequest {
                chat_id: inbound.chat_id,
                text: &reply,
                reply_to_message_id: Some(inbound.message_id),
                parse_mode: None,
                allow_sending_without_reply: Some(true),
            })
            .await?;

        info!(
            chat_id = inbound.chat_id,
            update_id = inbound.update_id,
            user_id = from_id,
            provider = %outcome.provider,
            model = %outcome.model,
            duration_ms = outcome.duration_ms,
            model_calls = outcome.model_calls,
            tool_calls = outcome.tool_calls_executed,
            prompt_tokens = outcome.usage.prompt_tokens,
            completion_tokens = outcome.usage.completion_tokens,
            total_tokens = outcome.usage.total_tokens,
            reply_chars = reply.chars().count(),
            "llm turn completed"
        );

        // Persist assistant/tool transcript + usage
        self.state
            .sessions
            .record_message(chat, ChatMessage::assistant(reply))
            .await;
        if let (Some(persistence), Some(conv_id)) = (&self.state.persistence, conversation_id) {
            let turn = TurnPersistence::from(&outcome);
            if let Err(err) = persistence.commit_turn(conv_id, sender_db_id, &turn).await {
                error!(
                    error = %err,
                    chat_id = inbound.chat_id,
                    update_id = inbound.update_id,
                    conversation_id = conv_id,
                    "failed to persist turn transcript/usage (reply already delivered)"
                );
            }
        }
        Ok(())
    }
}

fn parse_command(text: &str) -> Option<(String, String)> {
    let t = text.trim();
    if !t.starts_with('/') {
        return None;
    }
    let mut parts = t.splitn(2, char::is_whitespace);
    let token = parts.next()?;
    let rest = parts.next().unwrap_or("").trim().to_owned();
    let cmd = token
        .split('@')
        .next()?
        .trim_start_matches('/')
        .to_lowercase();
    if cmd.is_empty() {
        None
    } else {
        Some((cmd, rest))
    }
}

#[async_trait]
impl UpdateProcessor for TelegramRuntime {
    async fn process(&self, update: ApiUpdate) -> Result<()> {
        self.process_update_inner(&update).await
    }
}

#[cfg(test)]
mod tests {
    use super::parse_command;

    #[test]
    fn parse_command_basic() {
        assert_eq!(parse_command("/start"), Some(("start".into(), "".into())));
        assert_eq!(
            parse_command("/ask@CosmagsBot hello there"),
            Some(("ask".into(), "hello there".into()))
        );
        assert_eq!(parse_command("hello"), None);
        assert_eq!(
            parse_command(" /reset  "),
            Some(("reset".into(), "".into()))
        );
    }
}
