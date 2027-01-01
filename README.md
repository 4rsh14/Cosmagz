# Cosmagz bot — Python original (archived)

> **Archived.** This is the original Python version of the Cosmagz (کسمگز)
> Telegram AI group chatbot, kept for reference and open-sourcing. It was
> superseded first by a TypeScript/Cloudflare Workers core (branch
> `typescript-worker`) and later by a Rust rewrite (branch `rust`).
> This codebase is unmaintained. See branch `main` for the full history.

Persian-first, trigger-based AI group bot: LLM chat with tools (search,
weather, prices, image generation, voice, media download, group/channel
administration, scheduled tasks), long-term memory, subscription plans
with quotas, moderation, and an optional web chat UI.

**Start here:** [`AGENT_GUIDE.md`](AGENT_GUIDE.md) — architecture, message
flow, module map, configuration, database schema, how to run and verify.

Quick start:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in your own token/keys — never commit .env
python scripts/check_setup.py
python -m app.main
```

License: MIT (see `LICENSE`).

> Note: the three web icons (`app/web/static/logo.png`, `favicon.png`,
> `apple-touch-icon.png`) are not in this branch yet — they are binary files
> and will be uploaded separately. Everything else is complete.
