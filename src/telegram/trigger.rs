#[derive(Debug, Clone)]
pub struct TriggerConfig {
    pub bot_usernames: Vec<String>,
    pub bot_names: Vec<String>,
}

impl TriggerConfig {
    pub fn new(bot_username: Option<String>, bot_names: Vec<String>) -> Self {
        let mut usernames = Vec::new();
        if let Some(u) = bot_username {
            let n = normalize(&u);
            if !n.is_empty() {
                usernames.push(n);
            }
        }
        let names = bot_names
            .into_iter()
            .map(|n| normalize(&n))
            .filter(|n| !n.is_empty())
            .collect();
        Self {
            bot_usernames: usernames,
            bot_names: names,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TriggerReason {
    PrivateChat,
    CommandAsk,
    MentionUsername,
    TextMention,
    ReplyToBot,
    NameMention,
}

#[derive(Debug, Clone, Default)]
pub struct TriggerInput<'a> {
    pub chat_type: &'a str,
    pub text: &'a str,
    pub reply_to_bot: bool,
    pub bot_user_id: Option<i64>,
    pub entities: &'a [crate::telegram::types::ApiMessageEntity],
}

pub fn utf16_slice(text: &str, offset: i64, length: i64) -> Option<&str> {
    if offset < 0 || length < 0 {
        return None;
    }
    let start_u = offset as usize;
    let end_u = start_u.checked_add(length as usize)?;
    let mut units = 0usize;
    let mut start_b = None;
    let mut end_b = None;
    for (idx, ch) in text.char_indices() {
        if units == start_u {
            start_b = Some(idx);
        }
        let next = units + ch.len_utf16();
        if units < end_u && next > end_u {
            return None;
        } // split codepoint
        if next == end_u {
            end_b = Some(idx + ch.len_utf8());
            break;
        }
        units = next;
    }
    if end_b.is_none() && units == end_u {
        end_b = Some(text.len());
    }
    let s = start_b?;
    let e = end_b?;
    text.get(s..e)
}

pub fn normalize(input: &str) -> String {
    input
        .trim()
        .to_lowercase()
        .replace(['\u{200c}', '\u{200f}'], " ")
        .replace('ي', "ی")
        .replace('ك', "ک")
        .replace('ة', "ه")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

fn parse_slash_command(norm: &str) -> Option<(String, String)> {
    let t = norm.trim();
    if !t.starts_with('/') {
        return None;
    }
    let token = t.split_whitespace().next()?;
    let mut parts = token.splitn(2, '@');
    let cmd = parts.next()?.trim_start_matches('/').to_owned();
    let target = parts.next().unwrap_or("").to_owned();
    if cmd.is_empty() {
        None
    } else {
        Some((cmd, target))
    }
}

pub fn should_respond(input: &TriggerInput<'_>, cfg: &TriggerConfig) -> Option<TriggerReason> {
    let is_private = input.chat_type == "private";
    let norm = normalize(input.text);
    if norm.is_empty() {
        return if is_private {
            Some(TriggerReason::PrivateChat)
        } else {
            None
        };
    }
    // Slash commands (/ask, /start, /help, /reset). /ask also works as a group trigger.
    if let Some((cmd, target)) = parse_slash_command(&norm) {
        let target_ok = target.is_empty()
            || cfg.bot_usernames.is_empty()
            || cfg.bot_usernames.iter().any(|u| u == &target);
        if target_ok && matches!(cmd.as_str(), "ask" | "start" | "help" | "reset") {
            return Some(TriggerReason::CommandAsk);
        }
    }
    if input.reply_to_bot {
        return Some(TriggerReason::ReplyToBot);
    }
    // Entity-based mentions (UTF-16 offsets per Telegram API).
    for entity in input.entities {
        match entity.kind.as_str() {
            "mention" => {
                if let Some(text) = utf16_slice(input.text, entity.offset, entity.length) {
                    let mention = normalize(text.trim_start_matches('@'));
                    if cfg.bot_usernames.iter().any(|u| u == &mention) {
                        return Some(TriggerReason::MentionUsername);
                    }
                }
            }
            "text_mention" => {
                if let (Some(bot_id), Some(user)) = (input.bot_user_id, entity.user.as_ref()) {
                    if user.id == bot_id {
                        return Some(TriggerReason::TextMention);
                    }
                }
            }
            _ => {}
        }
    }
    // Name mentions (Persian/English) - only when bot name appears as a word-ish token.
    let compact_norm = norm.replace(' ', "");
    for name in &cfg.bot_names {
        if name.is_empty() {
            continue;
        }
        let compact_name = name.replace(' ', "");
        if norm.contains(name) || (!compact_name.is_empty() && compact_norm.contains(&compact_name))
        {
            return Some(TriggerReason::NameMention);
        }
    }
    if is_private {
        Some(TriggerReason::PrivateChat)
    } else {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::telegram::types::{ApiMessageEntity, ApiUser};

    fn cfg() -> TriggerConfig {
        TriggerConfig::new(
            Some("CosmagsBot".into()),
            vec!["کسمگز".into(), "cosmags".into()],
        )
    }

    fn inp<'a>(
        chat_type: &'a str,
        text: &'a str,
        reply_to_bot: bool,
        entities: &'a [ApiMessageEntity],
    ) -> TriggerInput<'a> {
        TriggerInput {
            chat_type,
            text,
            reply_to_bot,
            bot_user_id: Some(999),
            entities,
        }
    }

    #[test]
    fn private_chat_triggers() {
        assert_eq!(
            should_respond(&inp("private", "hello", false, &[]), &cfg()),
            Some(TriggerReason::PrivateChat)
        );
    }

    #[test]
    fn group_needs_trigger() {
        assert_eq!(
            should_respond(&inp("group", "hello everyone", false, &[]), &cfg()),
            None
        );
    }

    #[test]
    fn ask_command_triggers() {
        assert_eq!(
            should_respond(&inp("group", "/ask what is rust", false, &[]), &cfg()),
            Some(TriggerReason::CommandAsk)
        );
        assert_eq!(
            should_respond(&inp("group", "/ask@cosmagsbot what", false, &[]), &cfg()),
            Some(TriggerReason::CommandAsk)
        );
    }

    #[test]
    fn mention_entity_triggers() {
        let text = "hey @CosmagsBot hi";
        let entities = vec![ApiMessageEntity {
            kind: "mention".into(),
            offset: 4,
            length: 11,
            url: None,
            user: None,
        }];
        assert_eq!(
            should_respond(&inp("supergroup", text, false, &entities), &cfg()),
            Some(TriggerReason::MentionUsername)
        );
    }

    #[test]
    fn text_mention_entity_triggers_by_user_id() {
        let text = "hi cosmags";
        let entities = vec![ApiMessageEntity {
            kind: "text_mention".into(),
            offset: 3,
            length: 7,
            url: None,
            user: Some(ApiUser {
                id: 999,
                is_bot: true,
                first_name: "Cosmags".into(),
                last_name: None,
                username: Some("CosmagsBot".into()),
            }),
        }];
        assert_eq!(
            should_respond(&inp("group", text, false, &entities), &cfg()),
            Some(TriggerReason::TextMention)
        );
    }

    #[test]
    fn reply_to_bot_triggers() {
        assert_eq!(
            should_respond(&inp("group", "thanks", true, &[]), &cfg()),
            Some(TriggerReason::ReplyToBot)
        );
    }

    #[test]
    fn persian_name_and_zwjn_trigger() {
        assert_eq!(
            should_respond(&inp("group", "سلام کسمگز چطوری؟", false, &[]), &cfg()),
            Some(TriggerReason::NameMention)
        );
        assert_eq!(
            should_respond(&inp("group", "کسم\u{200c}گز کمک کن", false, &[]), &cfg()),
            Some(TriggerReason::NameMention)
        );
    }

    #[test]
    fn utf16_offset_handles_emoji() {
        let text = "🙂 @CosmagsBot hi";
        // "🙂 " is 3 UTF-16 units (2 for emoji + 1 space)
        let entities = vec![ApiMessageEntity {
            kind: "mention".into(),
            offset: 3,
            length: 11,
            url: None,
            user: None,
        }];
        assert_eq!(
            should_respond(&inp("group", text, false, &entities), &cfg()),
            Some(TriggerReason::MentionUsername)
        );
    }
}
