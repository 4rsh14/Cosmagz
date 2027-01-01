# Cosmagz bot — TypeScript / Cloudflare Workers core (archived)

> **Archived.** This is the TypeScript/Cloudflare Workers engine of the
> Cosmagz (کسمگز) Telegram AI group chatbot. For a period the project was
> dual-engine: this Workers core ran in production while the Python daemon
> (branch `python`) was the fallback/reference engine. Both were later
> superseded by a Rust rewrite (branch `rust`). This codebase is
> unmaintained. See branch `main` for the full history.

Serverless Telegram bot core on Cloudflare Workers with D1 (database,
see `migrations/`) and KV bindings (see `wrangler.jsonc`): LLM chat with
tools, group management, quotas and scheduled tasks.

**Start here:** [`AGENT_GUIDE.md`](AGENT_GUIDE.md) describes the overall
project architecture and message flow.

Quick start:

```bash
npm install
cp .dev.vars.example .dev.vars   # fill in your own token/keys — never commit it
npm run typecheck
npm test
npm run dev        # local wrangler dev
npm run deploy     # deploy to your own Cloudflare account
```

You will need your own Cloudflare account and your own D1/KV resources;
replace the placeholder IDs in `wrangler.jsonc` with yours.

License: MIT (see `LICENSE`).
