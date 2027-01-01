use std::time::Duration;

use anyhow::{anyhow, Context};
use reqwest::Client;
use serde::de::DeserializeOwned;
use serde::Serialize;

use super::types::{ApiResponse, ApiUpdate, ApiUser, ResponseParameters, SendMessageRequest};

pub const TELEGRAM_MAX_MESSAGE_CHARS: usize = 4096;

fn split_at_char_index(s: &str, char_idx: usize) -> (&str, &str) {
    let byte_idx = s
        .char_indices()
        .nth(char_idx)
        .map(|(i, _)| i)
        .unwrap_or(s.len());
    s.split_at(byte_idx)
}

pub(crate) fn chunk_text(text: &str, max_chars: usize) -> Vec<String> {
    if max_chars == 0 {
        return vec![text.to_owned()];
    }
    if text.chars().count() <= max_chars {
        return vec![text.to_owned()];
    }
    let mut chunks = Vec::new();
    let mut rest = text;
    while !rest.is_empty() {
        let rest_chars = rest.chars().count();
        if rest_chars <= max_chars {
            chunks.push(rest.to_owned());
            break;
        }
        let (mut head, mut tail) = split_at_char_index(rest, max_chars);
        // Prefer newline boundary when it keeps a reasonable chunk.
        if let Some(nl) = head.rfind('\n') {
            if nl >= head.len() / 2 {
                let (h, t) = rest.split_at(nl + 1);
                head = h;
                tail = t;
            }
        }
        if head.is_empty() {
            // Should not happen, but avoid an infinite loop.
            let (h, t) = split_at_char_index(rest, 1);
            head = h;
            tail = t;
        }
        chunks.push(head.to_owned());
        rest = tail;
    }
    if chunks.is_empty() {
        chunks.push(String::new());
    }
    chunks
}

#[derive(Clone)]
pub struct TelegramClient {
    http: Client,
    base: String,
}

#[derive(Debug)]
pub struct TelegramApiError {
    pub status: u16,
    pub code: Option<i32>,
    pub description: String,
    pub retry_after: Option<u64>,
}

impl std::fmt::Display for TelegramApiError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "telegram api error status={} code={:?}: {}",
            self.status, self.code, self.description
        )
    }
}
impl std::error::Error for TelegramApiError {}

impl TelegramClient {
    pub fn new(http: Client, token: &str) -> Self {
        Self {
            http,
            base: format!("https://api.telegram.org/bot{token}"),
        }
    }

    pub fn with_base_url(http: Client, base_url: &str) -> Self {
        Self {
            http,
            base: base_url.trim_end_matches('/').to_owned(),
        }
    }

    async fn post_json<T: DeserializeOwned, B: Serialize>(
        &self,
        method: &str,
        body: &B,
    ) -> anyhow::Result<T> {
        let url = format!("{}/{}", self.base, method);
        let resp = self
            .http
            .post(url)
            .json(body)
            .send()
            .await
            .with_context(|| format!("telegram {method} request failed"))?;
        let status = resp.status().as_u16();
        let parsed: ApiResponse<T> = resp
            .json()
            .await
            .with_context(|| format!("telegram {method} invalid json"))?;
        if !parsed.ok {
            let params = parsed
                .parameters
                .unwrap_or(ResponseParameters { retry_after: None });
            return Err(anyhow!(TelegramApiError {
                status,
                code: parsed.error_code,
                description: parsed
                    .description
                    .unwrap_or_else(|| "unknown telegram error".to_owned()),
                retry_after: params.retry_after,
            }));
        }
        parsed
            .result
            .ok_or_else(|| anyhow!("telegram {method} missing result"))
    }

    pub async fn get_me(&self) -> anyhow::Result<ApiUser> {
        self.post_json("getMe", &serde_json::json!({})).await
    }

    pub async fn get_updates(
        &self,
        offset: Option<i64>,
        timeout_secs: u64,
    ) -> anyhow::Result<Vec<ApiUpdate>> {
        let mut body = serde_json::json!({
            "timeout": timeout_secs,
            "allowed_updates": ["message","edited_message","channel_post","edited_channel_post","callback_query","my_chat_member","chat_member"],
        });
        if let Some(offset) = offset {
            body["offset"] = serde_json::json!(offset);
        }
        self.post_json("getUpdates", &body).await
    }

    pub async fn send_message(
        &self,
        req: &SendMessageRequest<'_>,
    ) -> anyhow::Result<serde_json::Value> {
        self.post_json("sendMessage", req).await
    }

    pub async fn send_message_chunked(&self, req: &SendMessageRequest<'_>) -> anyhow::Result<()> {
        for (i, chunk) in chunk_text(req.text, TELEGRAM_MAX_MESSAGE_CHARS)
            .into_iter()
            .enumerate()
        {
            let part = SendMessageRequest {
                chat_id: req.chat_id,
                text: &chunk,
                reply_to_message_id: if i == 0 {
                    req.reply_to_message_id
                } else {
                    None
                },
                parse_mode: req.parse_mode,
                allow_sending_without_reply: req.allow_sending_without_reply,
            };
            self.send_message(&part).await?;
        }
        Ok(())
    }

    pub async fn send_chat_action(&self, chat_id: i64, action: &str) -> anyhow::Result<bool> {
        self.post_json(
            "sendChatAction",
            &serde_json::json!({"chat_id": chat_id, "action": action}),
        )
        .await
    }

    pub async fn edit_message_text(
        &self,
        chat_id: i64,
        message_id: i64,
        text: &str,
    ) -> anyhow::Result<serde_json::Value> {
        self.post_json(
            "editMessageText",
            &serde_json::json!({"chat_id": chat_id, "message_id": message_id, "text": text}),
        )
        .await
    }

    pub async fn delete_message(&self, chat_id: i64, message_id: i64) -> anyhow::Result<bool> {
        self.post_json(
            "deleteMessage",
            &serde_json::json!({"chat_id": chat_id, "message_id": message_id}),
        )
        .await
    }

    pub async fn answer_callback_query(
        &self,
        callback_query_id: &str,
        text: Option<&str>,
    ) -> anyhow::Result<bool> {
        let mut body = serde_json::json!({"callback_query_id": callback_query_id});
        if let Some(text) = text {
            body["text"] = serde_json::json!(text);
        }
        self.post_json("answerCallbackQuery", &body).await
    }
}

pub fn retry_after(err: &anyhow::Error) -> Option<Duration> {
    err.downcast_ref::<TelegramApiError>()
        .and_then(|e| e.retry_after)
        .map(Duration::from_secs)
}

#[cfg(test)]
mod tests {
    use super::chunk_text;

    #[test]
    fn chunk_text_short_passthrough() {
        assert_eq!(chunk_text("hello", 4096), vec!["hello".to_owned()]);
    }

    #[test]
    fn chunk_text_splits_long_text() {
        let text = "a".repeat(5000);
        let chunks = chunk_text(&text, 4096);
        assert_eq!(chunks.len(), 2);
        assert_eq!(chunks[0].chars().count(), 4096);
        assert_eq!(chunks[1].chars().count(), 904);
        assert_eq!(chunks.concat(), text);
    }

    #[test]
    fn chunk_text_prefers_newline() {
        let text = format!("{}\n{}", "a".repeat(3000), "b".repeat(2000));
        let chunks = chunk_text(&text, 4096);
        assert_eq!(chunks.len(), 2);
        assert!(chunks[0].ends_with('\n'));
        assert_eq!(chunks.concat(), text);
    }

    #[test]
    fn chunk_text_keeps_unicode() {
        let text = "🙂".repeat(5000);
        let chunks = chunk_text(&text, 4096);
        assert_eq!(
            chunks.iter().map(|c| c.chars().count()).sum::<usize>(),
            5000
        );
        assert!(chunks.iter().all(|c| c.chars().count() <= 4096));
        assert_eq!(chunks.concat(), text);
    }
}
