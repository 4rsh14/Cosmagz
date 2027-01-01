# Cosmagz bot — Rust rewrite

This is the Rust version of the Cosmagz (کسمگز) Telegram AI group chatbot:
a single lightweight binary with embedded PostgreSQL, health checks,
group management and web tools. It superseded the Python original (branch
`python`) and the TypeScript/Cloudflare Workers core (branch
`typescript-worker`). See branch `main` for the full history, and
[`docs/RUST_MIGRATION_ROADMAP.md`](docs/RUST_MIGRATION_ROADMAP.md) for how
the migration was done.

Quick start:

```bash
cp .env.example .env   # fill in your own token/keys — never commit .env
cargo build --release
./target/release/cosmags
```

Configuration is entirely through environment variables documented in
`.env.example`: Telegram bot token, owner Telegram ID, any
OpenAI-compatible LLM endpoint, and a PostgreSQL `DATABASE_URL`
(migrations in `migrations/` are embedded and applied on startup).
A `Dockerfile` and `render.yaml` are included for container deploys.

License: MIT (see `LICENSE`).
