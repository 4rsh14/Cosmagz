//! Bot identity loaded once from `soul.md` at startup and cached in memory.
//!
//! The file is never re-read per request: [`Identity::load`] runs a single
//! time during boot and the resulting value is shared through
//! [`crate::AppState`]. The full markdown is retained so it can serve as the
//! LLM system prompt (personality + guardrails).

use anyhow::Context;

/// Parsed identity from `soul.md`.
#[derive(Debug, Clone)]
pub struct Identity {
    /// Full original markdown, used as the system prompt.
    pub raw: String,
    pub persian_name: String,
    pub english_name: String,
    pub developer: String,
    pub telegram: String,
    pub github: String,
    pub github_pages: String,
}

impl Identity {
    /// Read and parse `soul.md` from a filesystem path. Called once at startup.
    pub fn load(path: &str) -> anyhow::Result<Self> {
        let raw = std::fs::read_to_string(path)
            .with_context(|| format!("read identity file {path:?}"))?;
        Self::parse(&raw)
    }

    /// Parse the `key: value` header lines out of the soul markdown.
    ///
    /// Split out from [`Self::load`] so the parsing is unit-testable without
    /// touching the filesystem. Free-form sections (Personality, Guardrails)
    /// are not parsed into fields but remain available in [`Self::raw`].
    pub fn parse(raw: &str) -> anyhow::Result<Self> {
        let mut persian_name = None;
        let mut english_name = None;
        let mut developer = None;
        let mut telegram = None;
        let mut github = None;
        let mut github_pages = None;

        for line in raw.lines() {
            let line = line.trim();
            let Some(rest) = line.strip_prefix("- ") else {
                continue;
            };
            // Split on the first colon; URLs in values contain further colons.
            let Some((key, value)) = rest.split_once(':') else {
                continue;
            };
            let value = value.trim();
            match key.trim() {
                "Bot name (Persian)" => persian_name = Some(value.to_owned()),
                "Bot name (English)" => english_name = Some(value.to_owned()),
                "Developer" => developer = Some(value.to_owned()),
                "Telegram" => telegram = Some(value.to_owned()),
                "GitHub" => github = Some(value.to_owned()),
                "GitHub Pages" => github_pages = Some(value.to_owned()),
                _ => {}
            }
        }

        let required = |field: &str, value: Option<String>| -> anyhow::Result<String> {
            value.ok_or_else(|| anyhow::anyhow!("missing `{field}` field in soul.md"))
        };

        Ok(Self {
            raw: raw.to_owned(),
            persian_name: required("Bot name (Persian)", persian_name)?,
            english_name: required("Bot name (English)", english_name)?,
            developer: required("Developer", developer)?,
            telegram: required("Telegram", telegram)?,
            github: required("GitHub", github)?,
            github_pages: required("GitHub Pages", github_pages)?,
        })
    }

    /// The cached identity text fed to the LLM as its system prompt.
    pub fn system_prompt(&self) -> &str {
        &self.raw
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // Compile-time view of the repo-root soul.md so the test validates the
    // real file without a runtime filesystem dependency.
    const SOUL: &str = include_str!("../soul.md");

    #[test]
    fn parses_bundled_soul() {
        let id = Identity::parse(SOUL).expect("soul.md must parse");
        assert_eq!(id.persian_name, "کسمگز");
        assert_eq!(id.english_name, "Cosmags");
        assert_eq!(id.developer, "Arshia (عرشیا)");
        assert_eq!(id.telegram, "@qvkem");
        assert!(id.github.contains("4rsh14"));
        assert!(id.github_pages.contains("4rsh14.github.io"));
        assert!(id.raw.contains("Personality"));
        assert!(id.raw.contains("Guardrails"));
        // Guardrail text must reach the system prompt.
        assert!(id.system_prompt().contains("OWNER_TELEGRAM_ID"));
    }
}
