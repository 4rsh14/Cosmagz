# Cosmagz (کسمگز) — all versions

Cosmagz is a Persian-first, trigger-based Telegram AI group chatbot by
[4rsh14](https://github.com/4rsh14). It went through three full rewrites;
**each version lives on its own branch** of this repository:

| Branch | Version | Stack | Status |
|---|---|---|---|
| [`python`](../../tree/python) | Python original | Python, aiogram 3, SQLAlchemy async, optional web chat UI | Archived, unmaintained |
| [`typescript-worker`](../../tree/typescript-worker) | TypeScript / Cloudflare Workers core | TypeScript, Cloudflare Workers + D1/KV | Archived, unmaintained |
| [`rust`](../../tree/rust) | Rust rewrite | Rust, embedded PostgreSQL, health checks, group management | Latest version |

## History

1. **Python** — the original bot: LLM chat with tools (search, weather,
   prices, image generation, voice, media download, group/channel
   administration, scheduled tasks), long-term memory, subscription plans
   with quotas, moderation, and a small web chat UI.
2. **TypeScript/Workers** — the project became dual-engine: a
   Cloudflare Workers core ran in production while the Python daemon was
   the fallback/reference engine.
3. **Rust** — a full rewrite for a single lightweight binary with embedded
   PostgreSQL.

**Start here:** [`AGENT_GUIDE.md`](AGENT_GUIDE.md) — a complete guide for an
AI agent (or human) who wants to understand, run, or revive the Python
original. Each branch has its own README with quick-start instructions.

> No real secrets are included anywhere in this repository. Every branch
> ships only `.env.example` / `.dev.vars.example` templates — copy one,
> fill in **your own** bot token and API keys, and never commit a real
> `.env`.

License: MIT (see `LICENSE`).
