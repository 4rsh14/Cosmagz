# AGENT_GUIDE — Cosmagz bot (Python original, archived)

Complete guide for an AI agent (or human) who wants to understand, run, or
revive this project. Written 2026-12-31 from the actual code at the archived
HEAD. Anything not verified in code is marked *(uncertain)*.

## 1. What this was

Cosmagz (کسمگز) is a trigger-based Telegram AI group chatbot, Persian-first.
It sat in Telegram groups (and private chats), stayed quiet until triggered
(reply to the bot, mention, name trigger, or a command), then answered with
an LLM that could call tools: web search/fetch, weather, prices, Wikipedia,
calculator, image generation, voice/TTS, media download (`/yoink`), channel
and group administration, scheduled tasks, and long-term memory about users
and groups. It had subscription plans with quotas (5-hour rolling window +
weekly limits, paid in Telegram Stars), group approval gating, moderation
(kick/mute/ban, discipline), welcome/farewell messages, and a small web chat
UI with Telegram Login Widget auth.

This archive is the **Python original** (aiogram 3, SQLAlchemy async). The
project later became dual-engine: a TypeScript/Cloudflare Workers core
(`src/`, kept here because it was part of how the bot actually ran) ran in
production while the Python daemon was the fallback/reference engine. The
whole thing was later superseded by a Rust rewrite; this Python version is
archived and unmaintained.

## 2. Architecture

```
Telegram ──polling (aiogram)──► app/bot/handlers (public/admin/moderation/callbacks)
                                   │ middleware: user/group resolution, quota, bans
                                   ▼
                              app/bot/pipeline.py  (trigger check, context build,
                                   │                cancellation, delivery)
                                   ▼
                              app/ai/service.py ──► app/ai/router.py ──► providers
                                   │  tool loop        (openai_compatible / gemini,
                                   │                    key pool with cooldown/rotation)
                                   ▼
                              app/tools/*  (search, weather, prices, telegram
                                            admin actions, memory, scheduler, …)
                                   │
              app/services/container.py wires everything (DI container)
                                   │
              app/database (SQLAlchemy async; SQLite default, Postgres via
                            DATABASE_URL) + alembic/ migrations
              app/memory (short-term window, long-term facts, semantic search)
              app/subscriptions (plans.yaml, quota, rate limit)
              app/scheduler (background scheduled tasks/reminders)
              app/web (optional web chat UI + webhook helpers)
```

TypeScript engine (`src/`): a Cloudflare Worker (wrangler.jsonc) with D1
(`migrations/0001_initial_schema.sql`), KV, a Durable Object per chat
(`src/state/chat_do.ts`), Vectorize for semantic memory, and a reduced tool
set. It received Telegram webhooks instead of polling. Its config template
is `.dev.vars.example`. **The Python bot does not need the TS engine to run.**

## 3. Message flow / logic

1. `app/main.py` loads settings (`.env` via pydantic-settings), builds the
   container, optionally starts the web UI server, retention loop and
   scheduler loop, then `dispatcher.start_polling(bot)`. On hosts that
   require a bound port (Render), it also binds a dummy HTTP port.
2. Middleware (`app/bot/middleware.py`) resolves/creates the user and group
   rows, applies bans and group-approval gating.
3. Handlers route commands; plain messages go through
   `app/bot/triggers.py` (mention/reply/name triggers) into
   `app/bot/pipeline.py`.
4. The pipeline checks quota (`app/subscriptions/quota.py`), builds context
   (recent messages + memories + group notes, prompt assembly in
   `app/ai/prompts/builder.py`), and calls the AI service with a live
   "thinking" status message the user can cancel.
5. `app/ai/service.py` runs the tool-calling loop against the selected
   provider/model (plan-based model selection, key pool rotation with
   cooldown on rate limits, optional proxy routing, fallback provider).
   Admin-only tools are only exposed to privileged callers.
6. The reply is split/formatted for Telegram (`app/bot/splitting.py`,
   `app/utils/markdown_v2.py`, `app/bot/delivery.py`), usage is recorded,
   memories are extracted (`app/memory/extraction.py`), and request logs
   are written with retention cleanup.

## 4. Modules map (Python)

- `app/main.py` — entry point, polling, loops, Render port binding.
- `app/config/` — `settings.py` (env vars), `app_config.py` (config/bot.yaml).
- `config/bot.yaml` — behavior/personality/triggers; `config/plans.yaml` —
  subscription plans, prices, quota limits.
- `app/bot/` — handlers (public ~commands for everyone, admin, moderation,
  callbacks, errors), middleware, pipeline, triggers, delivery, bot_guard.
- `app/ai/` — service (tool loop), router (model/provider choice),
  key_pool, providers (OpenAI-compatible incl. OpenRouter/Groq-style APIs,
  Gemini), prompt builder.
- `app/tools/` — one file per tool family: search, web_fetch, weather,
  prices, wiki, calculator, image_gen, voice/tts, media downloader
  (yt-dlp), telegram_tools (group/channel actions), admin_tools,
  scheduled_tasks, user_memory, stars_tools (payments/gifts), discipline,
  host_status, network_security (SSRF guards), content_extractor,
  lightpanda_browser (optional headless browser).
- `app/database/` — models + repositories (see schema below), monitoring.
- `app/memory/` — short-term, long-term facts, semantic retrieval,
  extraction, service facade.
- `app/subscriptions/` — plans, quota engine, rate limiting.
- `app/scheduler/` — scheduled tasks execution loop.
- `app/services/` — container (DI), welcome/farewell, group activation,
  media downloader, TTS, metrics, error tracker, retention, concurrency,
  admin notifier.
- `app/web/` — optional web chat (auth via Telegram Login Widget,
  sessions, chat API, static UI in `app/web/static/`).
- `app/users/`, `app/groups/`, `app/admin/` — domain services.
- `scripts/` — setup check, DB backup/restore, SQLite→Postgres migration.
- `tests/` — pytest suite (asyncio auto mode); `test/` — Node tests for
  the TS engine.

## 5. Configuration (env vars, names + purpose only)

Copy `.env.example` to `.env`. Required to boot:

- `TELEGRAM_BOT_TOKEN` — BotFather token. `ADMIN_TELEGRAM_ID` — numeric
  Telegram ID of the super-admin. `TELEGRAM_PROXY_URL` — optional outbound
  SOCKS/HTTP proxy for Telegram/remote services.
- `DATABASE_URL` — SQLAlchemy async URL; default local SQLite file.
  Postgres example shape is in `.env.example`. `DB_POOL_*`, `AUTO_MIGRATE`,
  retention/backup knobs (`REQUEST_LOG_RETENTION_DAYS`,
  `SCHEDULED_TASK_RETENTION_DAYS`, `RETENTION_BATCH_SIZE`,
  `DATABASE_SIZE_LIMIT_MB`, `BACKUP_STALE_AFTER_HOURS`).
- LLM: `LLM_PROVIDER`, `DEFAULT_MODEL` (+ per-plan `FREE/PRO/PLUS/ULTRA/
  ADMIN_MODEL` in settings), `LLM_BASE_URL`, `LLM_API_KEY` / `LLM_API_KEYS`
  (comma-separated pool), or provider keys `OPENAI_API_KEY`,
  `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `GROQ_API_KEY` (each also has a
  plural pool variant). `LLM_PROXY_URL` + proxy key for gateway routing,
  `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES`, `LLM_KEY_COOLDOWN_SECONDS`,
  fallback provider/model settings.
- Optional services: `CLOUDFLARE_ACCOUNT_ID`/`CLOUDFLARE_API_TOKEN` and
  `HUGGINGFACE_API_TOKEN` (image generation), search backends
  (`SEARCH_BACKEND_PRIMARY/FALLBACK`, `SEARXNG_BASE_URL`, `TAVILY_API_KEY`,
  `TINYFISH_API_KEY`), STT (`STT_ENABLED`, `STT_PROVIDER`, `STT_BASE_URL`),
  Lightpanda browser (`LIGHTPANDA_*`).
- Web UI: `WEB_UI_ENABLED`, `WEB_SESSION_SECRET` (required when enabled),
  `WEB_SESSION_TTL_DAYS`, `WEB_PUBLIC_BASE_URL`, `WEB_LOGIN_MAX_AGE_SECONDS`.
- Misc: `BOT_NAME_EN/FA`, `PLANS_FILE`, `BOT_CONFIG_FILE`, `LOG_LEVEL`,
  `LOG_DIR`, `STORAGE_MODE`, `ADMIN_ERROR_NOTIFICATIONS`.

Never commit a real `.env` or `.dev.vars`; both are gitignored.

## 6. Database schema

SQLAlchemy models in `app/database/models/`, Alembic migrations in
`alembic/versions/` (initial schema → subscription expiry → scheduled
tasks → last-response → web sessions). Tables:

- `users` — Telegram user, plan, subscription expiry, ban state.
- `groups` — chat, approval/enabled state, context limit, notes.
- `messages` — stored conversation messages for context/memory.
- `memories` — long-term facts about users/groups.
- `usage_records` — quota accounting per request.
- `request_logs` — request/response logs (retention-cleaned).
- `scheduled_tasks` — user/agent scheduled jobs with continuity context.
- `admin_actions` — audit log of admin operations.
- `web_sessions` — web chat login sessions.

SQLite runs in WAL mode; Postgres is supported via `DATABASE_URL`
(asyncpg). `scripts/migrate_sqlite_to_postgres.py` migrates between them;
`scripts/backup_*.py` / `restore_postgres.py` handle backups.

## 7. External services

Telegram Bot API (polling for Python, webhook for the Worker); an
OpenAI-compatible LLM endpoint (OpenRouter was the production choice) or
Gemini; optional search (DuckDuckGo default, SearXNG/Tavily/TinyFish);
image generation (Cloudflare Workers AI FLUX / Hugging Face / Pollinations);
edge-tts for voice; yt-dlp for media download; optional Lightpanda
headless browser. All are keyed by env vars above; the bot degrades
per-feature when a key is absent *(verify per tool before relying on it)*.

## 8. Run it locally (Python)

```bash
python3 -m venv .venv && . .venv/bin/activate   # Python >= 3.11
pip install -r requirements.txt                  # or: uv sync
cp .env.example .env                             # fill TELEGRAM_BOT_TOKEN,
                                                 # ADMIN_TELEGRAM_ID, LLM_*
python scripts/check_setup.py                    # preflight, no Telegram call
python -m app.main                               # starts polling
```

Windows: `setup.bat` then `run.bat` (`stop.bat`, `check.bat`).
Linux/macOS: `./setup.sh`, `./run.sh`, `./stop.sh`, `./check.sh`.
Migrations: `alembic upgrade head` (or `AUTO_MIGRATE` on boot, see
settings). Add the bot to a group, make it admin for moderation features,
and trigger it by replying to it or mentioning it.

TypeScript engine (optional, historical): `npm install`, copy
`.dev.vars.example` to `.dev.vars`, create your own D1/KV/Vectorize
resources and put their IDs in `wrangler.jsonc` (archived copy has
placeholder IDs), then `npx wrangler dev` / `deploy`, and point the
Telegram webhook at the Worker with the secret token header.

## 9. Deployment history (as found in code/docs)

- Python daemon ran on Render as a web service (dummy port binding in
  `app/main.py` exists for that) and/or a plain VPS/systemd host
  *(exact final topology uncertain from code alone)*.
- The TS core ran on Cloudflare Workers (D1/KV/Durable Objects/Vectorize)
  and was described in-repo as the production engine, Python as fallback.
- Database moved SQLite → Postgres (Supabase was used at some point) for
  the Python side; D1 for the Worker. Migration audits were removed from
  this archive; the migration scripts remain.
- Superseded by a Rust rewrite with embedded Postgres; that is a different
  codebase and not included here.

## 10. Verify it works

```bash
python -m compileall app scripts tests   # syntax check, executes nothing
pip install -r requirements-dev.txt
pytest -q                                # full Python suite
python scripts/check_setup.py            # config preflight
```

Then run the bot with a test token, `/start` it in private, add it to a
test group, trigger a reply, and check quota/memory/scheduler behavior.
Node side: `npm test` runs `test/*.test.mjs`.

## 11. Known limitations / archive notes

- Archived 2026-12-31, unmaintained; dependency pins are from that era
  (aiogram 3.x, SQLAlchemy 2.1, pydantic 2.14). Lockfiles (`uv.lock`,
  `package-lock.json`) were removed for a lean archive — resolve from
  `pyproject.toml` / `package.json`.
- Personal identifiers that were in the private repo (admin Telegram ID
  in docs/tests, Render hostname, Cloudflare D1/KV resource IDs) were
  replaced with placeholders in this archive. No real bot tokens or API
  keys were found in the archived HEAD; still, do not publish the
  original private git history without auditing it first.
- Some admin tools are powerful by design (bash/host status, group
  administration). Review `app/tools/admin_*` and the permission checks
  before running this publicly.
- Guest mode, Stars payments and newer Bot API features were in flux;
  treat those paths as experimental.
