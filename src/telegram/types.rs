use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Debug, Clone, Deserialize)]
pub struct ApiResponse<T> {
    pub ok: bool,
    pub result: Option<T>,
    pub description: Option<String>,
    pub error_code: Option<i32>,
    pub parameters: Option<ResponseParameters>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ResponseParameters {
    pub retry_after: Option<u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ApiUser {
    pub id: i64,
    pub is_bot: bool,
    pub first_name: String,
    #[serde(default)]
    pub last_name: Option<String>,
    #[serde(default)]
    pub username: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ApiChat {
    pub id: i64,
    #[serde(rename = "type")]
    pub kind: String,
    #[serde(default)]
    pub title: Option<String>,
    #[serde(default)]
    pub username: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ApiMessageEntity {
    #[serde(rename = "type")]
    pub kind: String,
    pub offset: i64,
    pub length: i64,
    #[serde(default)]
    pub url: Option<String>,
    #[serde(default)]
    pub user: Option<ApiUser>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ApiMessage {
    pub message_id: i64,
    #[serde(default)]
    pub from: Option<ApiUser>,
    pub chat: ApiChat,
    #[serde(default)]
    pub date: i64,
    #[serde(default)]
    pub text: Option<String>,
    #[serde(default)]
    pub entities: Vec<ApiMessageEntity>,
    #[serde(default)]
    pub reply_to_message: Option<Box<ApiMessage>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ApiCallbackQuery {
    pub id: String,
    pub from: ApiUser,
    #[serde(default)]
    pub message: Option<ApiMessage>,
    #[serde(default)]
    pub data: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ApiChatMemberUpdated {
    pub chat: ApiChat,
    pub from: ApiUser,
    #[serde(default)]
    pub date: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ApiUpdate {
    pub update_id: i64,
    #[serde(default)]
    pub message: Option<ApiMessage>,
    #[serde(default)]
    pub edited_message: Option<ApiMessage>,
    #[serde(default)]
    pub channel_post: Option<ApiMessage>,
    #[serde(default)]
    pub edited_channel_post: Option<ApiMessage>,
    #[serde(default)]
    pub callback_query: Option<ApiCallbackQuery>,
    #[serde(default)]
    pub my_chat_member: Option<ApiChatMemberUpdated>,
    #[serde(default)]
    pub chat_member: Option<ApiChatMemberUpdated>,
    #[serde(flatten)]
    pub extra: std::collections::HashMap<String, Value>,
}

#[derive(Debug, Clone, Serialize)]
pub struct SendMessageRequest<'a> {
    pub chat_id: i64,
    pub text: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reply_to_message_id: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub parse_mode: Option<&'a str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub allow_sending_without_reply: Option<bool>,
}

#[derive(Debug, Clone)]
pub struct InboundMessage {
    pub update_id: i64,
    pub message_id: i64,
    pub chat_id: i64,
    pub chat_type: String,
    pub chat_title: Option<String>,
    pub from_id: Option<i64>,
    pub from_username: Option<String>,
    pub from_first_name: Option<String>,
    pub from_last_name: Option<String>,
    pub text: String,
    pub reply_to_bot: bool,
    pub date: i64,
    pub entities: Vec<ApiMessageEntity>,
}
