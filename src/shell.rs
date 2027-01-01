//! Owner-only `shell_exec` tool.
//!
//! Unlike a raw shell, this never runs `sh -c` / `bash -c`: the command line is
//! split into a program and arguments and executed directly, while shell
//! metacharacters (`; | & > < ` $()`, newlines) are rejected. Execution has a
//! 30s timeout and kills the child on drop. Access is gated primarily by the
//! dispatcher ([`crate::dispatch`]); the in-tool owner check is defense in depth.

use std::time::Duration;

use async_trait::async_trait;
use serde_json::{json, Value};

use crate::tools::{Tool, ToolContext};

/// Shell control characters that cannot be expressed without a shell and are
/// therefore rejected outright.
const FORBIDDEN: &[char] = &[';', '|', '&', '>', '<', '`', '$', '(', ')', '\n', '\r'];

/// Maximum captured output returned to the LLM (characters).
const MAX_OUTPUT_CHARS: usize = 8_000;

/// Parse a command line into `(program, args)` without invoking a shell.
///
/// # Errors
/// Returns an error for an empty command or any forbidden metacharacter.
pub fn parse_command(command: &str) -> anyhow::Result<(String, Vec<String>)> {
    if let Some(found) = command.chars().find(|c| FORBIDDEN.contains(c)) {
        anyhow::bail!(
            "command contains a forbidden shell metacharacter: {:?}",
            found
        );
    }

    let mut parts = command.split_whitespace();
    let program = parts
        .next()
        .ok_or_else(|| anyhow::anyhow!("empty command"))?
        .to_string();
    let args = parts.map(str::to_string).collect();

    Ok((program, args))
}

/// Truncate output on a character boundary with a marker.
fn truncate_chars(text: String) -> String {
    if text.chars().count() <= MAX_OUTPUT_CHARS {
        return text;
    }
    let kept: String = text.chars().take(MAX_OUTPUT_CHARS).collect();
    format!("{kept}\n...[output truncated]...")
}

/// The `shell_exec` LLM tool. Restricted to the bot owner.
pub struct ShellExecTool;

#[async_trait]
impl Tool for ShellExecTool {
    fn name(&self) -> &'static str {
        "shell_exec"
    }

    fn schema(&self) -> Value {
        json!({
            "type": "function",
            "function": {
                "name": "shell_exec",
                "description": "Execute a program directly on the host (no shell, no pipes or redirection). Owner only. 30 second timeout.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command": {
                            "type": "string",
                            "description": "Program and arguments separated by whitespace. Shell metacharacters are rejected."
                        }
                    },
                    "required": ["command"]
                }
            }
        })
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> anyhow::Result<String> {
        // Defense in depth: the dispatcher should already have refused, but a
        // direct call must never execute for a non-owner.
        if !ctx.is_owner() {
            anyhow::bail!("permission denied: `shell_exec` is owner-only");
        }

        let command = args
            .get("command")
            .and_then(Value::as_str)
            .ok_or_else(|| anyhow::anyhow!("missing required string parameter `command`"))?;

        let (program, arguments) = parse_command(command)?;

        let mut cmd = tokio::process::Command::new(program);
        cmd.args(&arguments);
        // Ensure a timed-out / dropped future does not orphan the child.
        cmd.kill_on_drop(true);

        let output = match tokio::time::timeout(Duration::from_secs(30), cmd.output()).await {
            Ok(Ok(output)) => output,
            Ok(Err(e)) => anyhow::bail!("failed to start `{command}`: {e}"),
            Err(_) => anyhow::bail!("command timed out after 30s and was killed"),
        };

        let mut result = String::new();
        result.push_str(&String::from_utf8_lossy(&output.stdout));
        if !output.stderr.is_empty() {
            result.push_str("\n[stderr]\n");
            result.push_str(&String::from_utf8_lossy(&output.stderr));
        }
        let code = output.status.code().unwrap_or(-1);
        result.push_str(&format!("\n[exit {code}]"));

        Ok(truncate_chars(result))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_simple_program_and_args() {
        let (program, args) = parse_command("echo hello world").unwrap();
        assert_eq!(program, "echo");
        assert_eq!(args, vec!["hello", "world"]);
    }

    #[test]
    fn rejects_empty_command() {
        assert!(parse_command("   ").is_err());
    }

    #[test]
    fn rejects_shell_metacharacters() {
        for bad in [
            "ls; rm -rf /",
            "id | sh",
            "a & b",
            "x > f",
            "x < f",
            "echo `id`",
            "echo $(id)",
            "a\nb",
        ] {
            let result = parse_command(bad);
            assert!(result.is_err(), "expected rejection for {bad:?}");
        }
    }

    #[test]
    fn allows_plain_arguments_without_metacharacters() {
        assert!(parse_command("ffmpeg -i in.oga -ar 16000 out.wav").is_ok());
    }

    #[test]
    fn truncation_is_char_safe() {
        let big = "کسمگز".repeat(3_000); // multi-byte Persian chars
        let out = truncate_chars(big);
        assert!(out.contains("[output truncated]"));
        assert!(out.chars().count() <= MAX_OUTPUT_CHARS + 32);
    }
}
