# Cosmags (کسمگز) — Rust Migration Roadmap & Status Report

Last updated: **2026-12-20**
Rust repo: `4rsh14/cosmags` (local: `telegram-agent/`) · Legacy Python reference: `4rsh14/cosmagz_bot` (local: `../cosmagz_bot`)

This file is both the Phase-0 audit map and the persistent migration report required by §33.
It is kept truthful: **no incomplete feature is marked `COMPLETED`.**

## Status vocabulary

| Status | Meaning |
|---|---|
| `COMPLETED` | Implemented, wired where applicable, and has passing automated verification. |
| `PARTIAL` | Some real implementation exists; a defined slice is done but the feature is not whole. |
| `BLOCKED` | Code may be written, but completion/verification needs an external dependency, secret, network, or decision. |
| `NOT_IMPLEMENTED` | No real implementation yet (config/types alone do not count). |
| `VERIFICATION_REQUIRED` | Code exists and compiles; live/end-to-end correctness has not been verified. |

---

## 1. Final architecture

**Modular monolith, not microservices.** The current crate is intentionally a set of flat
modules under `src/` (the codebase's existing convention). The target bounded contexts from the
brief (`telegram/`, `ai/`, `tools/`, `database/`, `memory/`, `subscriptions/`, `scheduler/`,
`web/`, `media/`, `security/`, `observability/`, …) are a **grouping guide, not a scaffold**: a
context directory/module is created only when it has real code and a clear responsibility. Empty
modules and fake trait impls are explicitly out of scope (brief §2.1, §26; AGENTS.md ponytail).

Current modules (all real, no empty files):

```
src/
  config.rs      env config + fail-closed owner-id normalization
  identity.rs    soul.md parsed once + cached as the LLM system identity
  http.rs        one shared reqwest::Client (pool/keep-alive/timeouts)
  session.rs     per-chat in-memory hot sessions, bounded history, TTL eviction
  ratelimit.rs   per-user monotonic sliding-window limiter + idle sweep
  tools.rs       Tool trait + private trust-boundary ToolContext
  dispatch.rs    ToolDispatcher: owner gating, dispatch, schema discovery
  shell.rs       owner-only shell_exec tool (no sh -c, denylist, timeout, output cap)
  health.rs      /health liveness + /ready readiness + 404/405 + timeouts
  lib.rs         composition root: AppState (DI) + run()/lifecycle
  main.rs        thin binary entrypoint -> cosmags::run()
```

**Dependency Injection / composition root.** Services are constructed once in `run()` and shared
through the cheap-to-clone `AppState` (`Arc`-backed fields). There is no scattered global state.
`AppState` today carries: `config`, `identity`, `http`, `sessions`, `tools` (`Arc<ToolDispatcher>`),
`ratelimit`, and `health` (`Arc<HealthState>`). Future runtimes (Telegram polling/webhook, LLM
service, DB pool, scheduler, web chat) receive the same `AppState`; handlers do not construct
clients or pools themselves.

**Provider extensibility (target, `NOT_IMPLEMENTED`).** All external integrations will sit behind
shared contracts, e.g. an `LlmProvider` trait (`complete`, later `stream`), with an OpenAI-compatible
`reqwest` implementation first and Gemini/local gateways added as providers without touching
Telegram/web/memory code. Model catalog, plans, tool availability, keys and quotas are
config/DB-driven, not hardcoded in handlers.

---

## 2. Feature matrix — legacy Python vs current Rust

Python column reflects the migration brief and the local legacy reference repo
(`../cosmagz_bot`, `4rsh14/cosmagz_bot`); deep file-level verification is reconciled separately.
Rust column is the audited state of this repository as of 2026-12-20.

| Area | Legacy Python (`cosmagz_bot`) | Rust (`cosmags`) status | Notes |
|---|---|---|---|
| Telegram long-poll/webhook runtime, handlers, callbacks, keyboards | Implemented (legacy) | `NOT_IMPLEMENTED` | No `telegram.rs`; token/config + health exist. `teloxide` not cached; raw-reqwest long-poll is the offline path. Live run `BLOCKED` on token + network. |
| Trigger detection (DM/mention/reply/`/ask`/custom/Persian ZWNJ) | Implemented (legacy) | `NOT_IMPLEMENTED` | No trigger module yet. |
| LLM client + real tool-calling loop | Implemented (legacy) | `NOT_IMPLEMENTED` | Config + shared HTTP client are the foundation; no `llm.rs`, no request/response/tool-loop. Next offline increment. |
| Tool registry / dynamic schemas / dispatch | Partial in legacy (approval not enforced) | `PARTIAL` | `Tool`, `ToolDispatcher::register/dispatch/schemas_for`, owner-only reservation, fail-closed gating are done + tested. Approval workflow and most tools are not. |
| `shell_exec` | Legacy used general shell (`sh -c`) | `PARTIAL` / `VERIFICATION_REQUIRED` | No shell, direct exec, metachar denylist, quote parser, 30s timeout, kill-on-drop, output cap, owner-only + audit warn. Validation/gating unit-tested; real child-process execution not integration-tested. |
| Other tools (search, fetch, calc, market, image, STT/TTS, media, PDF, telegram-mgmt, admin) | Present in legacy (quality varies) | `NOT_IMPLEMENTED` | Only `shell_exec` exists. No weather/Wikipedia tools by design (use search/fetch). |
| Interactive tool approval (`requires_approval`) | Declared but not enforced (legacy bug #4) | `NOT_IMPLEMENTED` | Owner **authorization** is enforced before `tool.call()`; the generic human approval workflow + per-args approval binding is not built. |
| Sessions / conversation history | Durable via DB in legacy | `PARTIAL` | In-memory per-chat history + TTL eviction done/tested; **not durable across restart**; DB persistence `NOT_IMPLEMENTED`. |
| Database / migrations / repositories | PostgreSQL + alembic in legacy | `NOT_IMPLEMENTED` | `sqlx 0.8.6` with postgres + sqlite drivers is cached; `DATABASE_URL` is parsed but no pool/migrations/repos. Live migrate/run `BLOCKED` on `DATABASE_URL`/psql. |
| Long-term / group memory + extraction/retrieval | Implemented; had IDOR (legacy bug #5) | `NOT_IMPLEMENTED` | Only short-term session history. The `target_user_id` IDOR must not be ported; ownership will be enforced at service + repository layer with tests. |
| Subscription plans + 5h/weekly quota engine | Free/Pro/Plus/Ultra; block-based 5h window (legacy bug #1), doc/config mismatch (#2) | `NOT_IMPLEMENTED` | The Rust `RateLimiter` is an anti-spam sliding window, **not** the plan/quota engine. No plans/quota/usage accounting yet. |
| Group management / activation approval / welcome / notes | Implemented (legacy) | `NOT_IMPLEMENTED` | — |
| Moderation / anti-spam rules | Implemented (legacy) | `PARTIAL` | Per-user rate limit + owner tool gating exist; content rules/ban/audit moderation are not. |
| Scheduler / recurring tasks | Implemented (legacy) | `NOT_IMPLEMENTED` | `tokio-cron-scheduler` not cached. The session/ratelimit eviction loops are internal cleanup, **not** user scheduled jobs. |
| Web chat + shared AI pipeline + auth | Implemented (legacy) | `NOT_IMPLEMENTED` | No web module. Telegram and web must later share one chat service (no duplicated AI logic). |
| Admin commands (`/user /setplan /resetquota /resetmemory /ban … /stars /gifts`) | Present in legacy | `NOT_IMPLEMENTED` | Owner identity + shell are the only admin-adjacent capability. |
| Media pipeline (ffmpeg, downloader, STT/TTS, vision, frames) | Partial in legacy | `NOT_IMPLEMENTED` | `ffmpeg` is installed in the runtime Docker image only; no Rust processing code. `whisper-rs`/`yt-dlp` integrations blocked/deferred. |
| Health/readiness/metrics server | Basic in legacy | `PARTIAL` | `/health` + `/ready` + 404/405 + timeouts + live `HealthState` done/unit-tested; `/metrics` and full dependency checks `NOT_IMPLEMENTED` (returns 404, not fake 200). Live adapter readiness `VERIFICATION_REQUIRED`. |
| Deployment (Docker / Render) | Present | `VERIFICATION_REQUIRED` | `Dockerfile`, `render.yaml`, health port exist; image build/run not verified this session. No commit/push performed. |
| Observability (logs/errors/metrics/audit) | Partial in legacy | `PARTIAL` | Structured `tracing` logs + request-scoped fields exist; error tracking, metrics registry, audit log, alerts `NOT_IMPLEMENTED`. |
| Tests / QA | pytest suite in legacy | `COMPLETED` for current Rust core | 26 offline Rust tests green; fmt + clippy `-D warnings` clean. No live external calls. |

---

## 3. Features migrated to Rust (real code)

- Fail-closed configuration and owner-id normalization (unset/empty/`0`/negative/non-numeric ⇒ no owner).
- Cached `soul.md` identity used as the system prompt source.
- Process-wide shared `reqwest::Client` (`AppState.http`).
- Per-chat in-memory `SessionStore`: bounded `VecDeque` history, chat-keyed isolation, TTL eviction + background task, token-usage counters, `/reset` support.
- Per-user monotonic sliding-window `RateLimiter` with idle-entry cleanup and background sweep.
- Tool platform core: `Tool` trait, private trust-boundary `ToolContext`, `ToolDispatcher` with owner-only gating, unknown-tool default-deny, and `schemas_for()` LLM discovery.
- Owner-only `shell_exec` tool: no `sh -c`, direct argv execution, metacharacter denylist, quote-aware parser, 30s timeout, `kill_on_drop`, bounded output, in-tool owner defense + audit warning.
- Health runtime: liveness `/health`, readiness `/ready` (503 until real adapters connect), path/method validation, `Allow` header, read/write timeouts, no secret leakage.
- Composition root / DI: `AppState` shares config, identity, HTTP, sessions, tools, rate limiter and health state; graceful ctrl-c shutdown.
- Deployment artifacts: multi-stage `Dockerfile` (ffmpeg + ca-certificates), `render.yaml` blueprint, `.env.example`.

## 4. New Rust-side improvements (not in legacy)

- Monotonic-clock (`Instant`) rate-limit windows resistant to wall-clock/NTP steps; deterministic injected time in tests.
- Rate-limiter idle-user sweep so the map cannot grow forever for one-off users.
- `ToolContext` fields made private with read-only getters: `is_owner` cannot be forged by struct literal or tool/LLM input; owner id derives solely from server config + authenticated user.
- Dispatcher schema filtering: owner-only tools are omitted from the model's tool list for non-owners, not just refused at execution.
- Real `/health` vs `/ready` split with live `AtomicBool` connectivity instead of a frozen startup 200 body; invalid path/method get 404/405 and idle connections time out.
- Explicit reservation of sensitive tool names (`system_stats`, `update_system`) as owner-only policy without advertising unimplemented tools.

---

## 5. Legacy bugs — resolution status in Rust

| # | Legacy problem | Rust status |
|---|---|---|
| 1 | 5-hour quota was a fixed **block** window, not rolling | Quota/subscription engine `NOT_IMPLEMENTED`. The existing `RateLimiter` is a true sliding window but is anti-spam, **not** plan quota. The future quota window semantics (rolling vs block) must be explicitly defined, documented, and tested. |
| 2 | Free weekly limit docs vs config mismatch | No plan config exists in Rust yet. Plans/limits will be config/DB-driven from one source of truth; legacy reference values: Free 30/5h · 300/wk, Pro 100/700, Plus 250/1050, Ultra 500/∞ weekly. **Not hardcoded.** |
| 3 | Ultra download-quality README vs actual max-resolution mismatch | Media quality profiles `NOT_IMPLEMENTED`; they will be a single config-driven profile set, so no README/code drift is possible. |
| 4 | `requires_approval` declared but never enforced | Owner **authorization** is enforced before `Tool::call` (stronger than legacy). The generic interactive approval workflow + approval bound to exact args is `NOT_IMPLEMENTED`. Do not claim approval is complete. |
| 5 | Memory tool IDOR: arbitrary `target_user_id` read/write of others' memory | Memory module `NOT_IMPLEMENTED`; no `target_user_id` attack surface is ported. Rule for when it is built: self-memory is always scoped to the authenticated `ToolContext` user at the service **and** repository layer; cross-user access requires explicit admin authorization; add ownership/security tests. |
| 6 | Dynamic context budget computed but a fixed value used on some path | Context builder `NOT_IMPLEMENTED`. When built, the real model/config token budget must flow into the single context-assembly path; no parallel hardcoded limit. |
| 7 | Some admin/request paths disabled TLS verification | `COMPLETED` (verified): the Rust `reqwest` client keeps default `rustls` verification; there is no `danger_accept_invalid_certs`/`verify=False` opt-out. |
| 8 | Shell executed via general shell (`sh -c` / `shell=True`) | `COMPLETED` for the no-shell execution model: direct `tokio::process::Command`, no shell string, metachar denylist, quote parser, timeout/kill, output cap, owner-only + audit. Live child-process execution remains `VERIFICATION_REQUIRED`. |

---

## 6. Database structure (target; current: none)

`NOT_IMPLEMENTED`. No pool, migrations, or repositories exist yet. `DATABASE_URL` is parsed and only
read by health readiness; there is no runtime consumer. `sqlx 0.8.6` (core, macros, postgres +
sqlite drivers) and `tokio-postgres` are present in the offline cargo cache; the brief's `0.7` was
superseded by cached `0.8.6`. Build DB-free using **runtime queries** (no compile-time checked
`query!` macro requiring a live DB).

Planned entities (brief §10.2): `User`, `Group`, `Message`, `Conversation`, `Memory`, `Usage`,
`RequestLog`, `AuditLog`, `ScheduledTask`, `WebSession`, `Subscription`, `SubscriptionPlan`,
`QuotaUsage`, `Provider`, `Model`, `ProviderKey`, `GroupSettings`, `UserSettings`,
`ToolExecution`, `ToolApproval`, `MediaJob`.

Repositories (no SQL in handlers/tools): `UserRepository`, `GroupRepository`, `MessageRepository`,
`MemoryRepository`, `UsageRepository`, `SubscriptionRepository`, `ScheduledTaskRepository`,
`AuditRepository`, `ProviderRepository`, `SessionRepository`. Messages/history/tool calls/results
and usage become durable; the in-memory `SessionStore` remains the hot cache, not the source of truth.

---

## 7. Provider / AI runtime structure

`NOT_IMPLEMENTED` (foundation `PARTIAL`: shared HTTP client + LLM config + identity).

Target: an `LlmProvider` async trait (`complete`, later `stream`) with an OpenAI-compatible
Chat Completions + tool-calling implementation over the shared `reqwest::Client`; Gemini and
self-hosted gateways added as providers. Data-driven model catalog (id, provider, api_model_name,
base_url, capabilities `chat/streaming/tool_calling/vision/audio/structured_output`, context window,
max output, priority, enabled, timeout). Model Router selects by plan/task/capability with
fallback; API-key pool does round-robin, cooldown, auth/quota/rate-limit classification and retry
with key rotation; exponential backoff + jitter, bounded retries, no infinite retry. Secrets never
logged. The tool loop reuses `ToolDispatcher::schemas_for` and `dispatch`, with an iteration cap
(default ~5, configurable), per-tool timeout, and tool-result feedback to the model.

---

## 8. Tool system structure

- Contract: `Tool { name, schema, call }` (`async_trait`), `ToolContext` (private fields, getters).
- Registry/discovery: `ToolDispatcher::register`, `schemas_for(ctx)`, `dispatch(name,args,ctx)`,
  `is_owner_only`. Unknown tool ⇒ error (default deny). Owner-only reservation list:
  `shell_exec`, `system_stats`, `update_system`.
- Enforcement order: owner-only policy check → (future) approval → lookup → `Tool::call`.
  Non-owner owner-only calls return a refusal and emit a `warn!` audit line; `tool.call()` is
  unreachable on that branch (proven by tests).
- `requires_approval` metadata + real approval workflow: `NOT_IMPLEMENTED`. When built, an approval
  is bound to the exact tool + arguments; changed arguments require re-approval (brief §25.3).

## 9. Permissions & approval

- Done: fail-closed owner identity; unforgeable `is_owner`; owner-only gating before execution;
  in-tool defense-in-depth; unknown-tool deny; shell restrictions; no secret in health output.
- Not done: generic approval workflow, role hierarchy (owner vs admin vs premium), persistent
  audit log, AES-GCM encryption of provider keys, web-session authorization, SSRF-safe fetch.
- Memory authorization rule (future): no client-controlled `target_user_id` for self-memory;
  ownership enforced in service + repository; admin cross-user access explicit and audited.

## 10. Tool inventory & status

| Tool | Status |
|---|---|
| `shell_exec` | `PARTIAL` / `VERIFICATION_REQUIRED` — owner-only, no-shell, denylist, quote parser, timeout, output cap; gating + validation unit-tested; live exec not integration-tested. |
| `system_stats`, `update_system` | `NOT_IMPLEMENTED` — reserved owner-only names; no implementation/registration; not advertised. `sysinfo` not cached. |
| Web search / fetch (SSRF-safe) | `NOT_IMPLEMENTED` (Tavily/SearXNG + fetch adapter planned). |
| Calculator | `NOT_IMPLEMENTED` (deterministic parser, no eval). |
| Crypto / Iran market / gold / FX | `NOT_IMPLEMENTED` (CoinGecko + replaceable TGJU-like adapters; no fabricated prices). |
| Image generation, STT, TTS | `NOT_IMPLEMENTED` (`WHISPER_*` config is currently unconsumed; whisper-rs blocked). |
| Media downloader / ffmpeg / PDF / documents | `NOT_IMPLEMENTED` (ffmpeg binary only). |
| Telegram management, admin, group/channel tools | `NOT_IMPLEMENTED`. |
| Memory / scheduler / subscription tools | `NOT_IMPLEMENTED`. |
| Dedicated Weather / Wikipedia | **Will not be built** — cover via search/fetch (brief §8.1, §26). |

---

## 11. Telegram runtime

`NOT_IMPLEMENTED`. No `src/telegram.rs`; no getUpdates/sendMessage path. Config
(`TELEGRAM_BOT_TOKEN`), owner gating, shared HTTP and health are ready. Because `teloxide` is not in
the offline cache and crates.io is throttled (HTTP 403), the offline-viable path is a **raw-reqwest
long-polling client** (`getUpdates` offset/timeout + `sendMessage`, `answerCallbackQuery`,
`editMessageText`, inline keyboards), with webhook mode + secret-token validation added when deps/
network allow. Trigger detection (DM, mention, reply-to-bot, `/ask`, custom per-chat triggers,
Persian/ZWNJ normalization) and the shared message pipeline are pending.

**API truth:** the brief's "Bot API 10.x Rich Messages", `InputRichBlock`, `<tg-math>/<tg-time>`,
checkbox and group ephemeral `sendMessage.receiver_user_id` do **not** exist in the public Telegram
Bot API / teloxide. Build the real subset (`b/strong/i/em/u/ins/s/del`, `code`, `pre`, links,
`tg-spoiler`, `tg-emoji`, blockquote; `InlineKeyboardMarkup`; ephemeral-to-user ≈
`answerCallbackQuery` alert / private reply), validate + plain-text fallback, and document it.
Never send `receiver_user_id`. Live verification `BLOCKED` on `TELEGRAM_BOT_TOKEN` + network.

## 12. Web chat

`NOT_IMPLEMENTED`. Must reuse the same application chat/AI service as Telegram (no duplicated
pipeline). Target auth: Telegram Login Widget HMAC + auth-date/replay checks, random session
token, store only a hash server-side, HttpOnly + Secure (HTTPS) + SameSite cookie, CSRF, POST
logout, session expiry/revocation, per-user conversation authorization. None of this exists yet.

## 13. Memory

`NOT_IMPLEMENTED`. Current state is short-term in-memory chat history only (session.rs). Long-term
user memory, group memory, extraction/importance/confidence, lexical retrieval, and
view/forget/clear controls are pending. User and group memory stay separated. The legacy
`target_user_id` IDOR (brief §11.4, bug #5) is explicitly not ported; ownership is enforced at the
service and repository layer with security tests.

## 14. Subscription & quota

`NOT_IMPLEMENTED`. Legacy reference plans (do **not** hardcode; config/DB-driven):

| Plan | 5-hour | Weekly |
|---|---:|---:|
| Free | 30 | 300 |
| Pro | 100 | 700 |
| Plus | 250 | 1050 |
| Ultra | 500 | unlimited |

The current `RateLimiter` is per-minute anti-spam, not this quota engine. The future engine needs
reserve/commit/refund, atomic usage updates, rolling-vs-block window semantics defined and tested,
usage accounting (tokens, tool use, duration, cost, model/provider), and plan-based model/context/
media-quality limits.

## 15. Scheduler

`NOT_IMPLEMENTED`. Persistent scheduled/recurring tasks, timezone handling, pause/resume/delete,
retry/history, and restart recovery are pending; `tokio-cron-scheduler` is not cached. Internal
session/ratelimit eviction loops are not user jobs.

## 16. Media pipeline

`NOT_IMPLEMENTED`. The runtime image installs `ffmpeg` and `ca-certificates`, but there is no Rust
download/transcode/frame/voice/PDF code. `WHISPER_MODEL_PATH` / `WHISPER_LANGUAGE` are parsed config
with no consumer until STT is actually built (preserved from the prior increment; flagged honestly
as reserved). `yt-dlp`, whisper.cpp/whisper-rs, and heavy media jobs are deferred/blocked; quality
profiles will be single-source config.

## 17. Security status

Done and tested: fail-closed owner id; unforgeable `ToolContext.is_owner`; dispatcher pre-execution
owner gate + audit warning; unknown-tool default deny; shell no-`sh -c` + denylist + quote parser +
timeout/kill + output cap; monotonic rate limiting + bounded map; health endpoint leaks no secrets
and validates method/path/timeouts; TLS verification left enabled.

Not done: SSRF-safe web fetch (private-range/redirect/DNS checks) — needed when fetch is built;
AES-GCM provider-key encryption + key rotation; persistent audit log; web session/CSRF/cookie
security; memory/service/repo ownership tests; approval workflow; per-tool/global/provider
multi-layer limits; retention/backup.

## 18. Deployment

- `Dockerfile`: multi-stage `rust:slim-bookworm` build → `debian:bookworm-slim` runtime with
  `ffmpeg`, `ca-certificates`, `libssl3`; copies binary + `soul.md`; `PORT=10000`; `CMD ./cosmags`.
- `render.yaml`: web service, Docker runtime, `healthCheckPath: /health`, `autoDeploy: true`;
  secrets stay in the Render dashboard, never in the blueprint.
- Health server binds `0.0.0.0:$PORT`; `/health` is liveness (200 degraded), `/ready` is readiness
  (503 until telegram+db connect).
- `VERIFICATION_REQUIRED`: image build and Render deploy were not run this session. The local
  crates.io 403/throttle is the dev-machine/network condition; the Render builder network is
  unverified. No commit or push was performed (brief rule 18). `origin` =
  `https://github.com/4rsh14/cosmags.git`, `main` tracks `origin/main`; current increment is
  uncommitted working-tree changes plus the pre-existing untracked `AGENTS.md`.

## 19. Real test / QA results (2026-12-20, offline)

Commands run from the repo root:

```
cargo test --offline
cargo fmt --all -- --check
cargo clippy --offline --all-targets -- -D warnings
```

Results:

- `cargo test --offline`: **26 passed; 0 failed; 0 ignored** (lib: 26, bin: 0, doctests: 0).
  Baseline at session start was 18; this increment added 6 health routing tests, 1 rate-limit
  cleanup test, 1 dispatcher schema-filter test.
- `cargo fmt --all -- --check`: clean (after `cargo fmt --all`).
- `cargo clippy --offline --all-targets -- -D warnings`: finished with no warnings/errors.

These are component/unit tests only. Not executed (need secrets/network/services): live Telegram
long-poll/send, real LLM tool-calling, PostgreSQL migrations/quota transactions, web auth,
media/ffmpeg/STT, real child-process shell execution, Docker/Render build.

## 20. Environment variables

| Variable | Parsed | Real runtime consumer today | Notes |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | yes | health readiness only | Telegram runtime `NOT_IMPLEMENTED`; live poll/send `BLOCKED`. |
| `OWNER_TELEGRAM_ID` | yes (normalized) | **yes** — ToolContext owner gate, shell/dispatch, health | Unset/0/invalid ⇒ no owner (fail-closed). |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | yes | health readiness only | LLM client `NOT_IMPLEMENTED`; no outbound model call yet. |
| `DATABASE_URL` | yes | health readiness only | DB pool `NOT_IMPLEMENTED`; live migrate/run `BLOCKED`. |
| `SESSION_TTL_SECONDS` / `SESSION_HISTORY_LIMIT` | yes | **yes** — `SessionStore` | Defaults 7200 / 15. |
| `RATE_LIMIT_PER_MIN` | yes | **yes** — `RateLimiter` (+ cleanup task) | Default 10; anti-spam, not plan quota. |
| `WHISPER_MODEL_PATH` / `WHISPER_LANGUAGE` | yes | none (reserved) | STT `BLOCKED` (whisper-rs not cached); no fake consumer. |
| `PORT` | yes | **yes** — health server | Default 10000 (Render injects `PORT`). |
| `RUST_LOG` | yes | **yes** — tracing filter | Default `info,cosmags=debug`. |

No secret value is logged; health reports missing variable **names** and booleans only.

## 21. Install & run

```bash
# Build/test offline using the cached cargo registry (no network needed for current deps)
cargo test --offline
cargo build --release --offline

# Configure
cp .env.example .env   # fill TELEGRAM_BOT_TOKEN, OWNER_TELEGRAM_ID, LLM_*, DATABASE_URL

# Run (requires the above secrets for live Telegram/LLM/DB; /health works without them)
cargo run --release

# Docker / Render
docker build -t cosmags . && docker run -p 10000:10000 --env-file .env cosmags
# render.yaml blueprint uses /health; set secrets in the Render dashboard.
```

Without `TELEGRAM_BOT_TOKEN` the process still boots and serves `/health` (200, `degraded`) and
`/ready` (503), by design.

## 22. External services / keys / decisions needed from the owner

- `TELEGRAM_BOT_TOKEN` (BotFather) and numeric `OWNER_TELEGRAM_ID`.
- LLM: `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` (any OpenAI-compatible tool-calling API).
- `DATABASE_URL` (PostgreSQL) for persistence/quota/memory; no local psql in this environment.
- Optional later: search provider (Tavily/SearXNG), image/STT/TTS/media providers, proxy/mirror
  (e.g. rsproxy) to fetch `teloxide`, `whisper-rs`, `tokio-cron-scheduler`, `sysinfo`.
- Explicit authorization for any `git commit` / `git push` / `gh` publish (brief rule 18). None was
  performed this session.

## 23. Unfinished features (honest backlog)

`NOT_IMPLEMENTED` unless noted: Telegram runtime + triggers + delivery; LLM provider/client +
live tool-calling loop + retry/key-pool/router/streaming; PostgreSQL pool/migrations/repos +
durable history/usage; long-term/group memory + extraction/retrieval/ownership; subscription plans
+ quota engine + usage accounting; scheduler; web chat + shared pipeline + auth/CSRF; group
management/moderation; admin commands; all tools beyond `shell_exec` (search, fetch+SSRF guard,
calculator, market data, image, STT/TTS, media/downloader/ffmpeg/PDF, telegram management);
interactive approval workflow; provider-key encryption + audit log; `/metrics` + error tracking +
alerts; retention/backup; graceful-shutdown of adapters/jobs; full docs set (ARCHITECTURE,
SECURITY, DEPLOY, TELEGRAM_RICH, etc.). `PARTIAL`: tool platform, sessions, rate limit, health/ops,
observability, deployment. `BLOCKED`: live Telegram/LLM/DB/media verification and blocked-crate
deps/secrets.

## 24. Known issues & real limitations

- Network: crates.io/static index returned HTTP 403 (~7.7s) with no proxy configured;
  `teloxide`, `whisper-rs`, `tokio-cron-scheduler`, `sysinfo` are not in the offline cache.
  `reqwest 0.12.28`, `sqlx 0.8.6` (postgres + sqlite), `async-trait`, `tokio` are cached.
- No live external verification this session: Telegram, LLM, Postgres, web auth, media, and real
  shell child-process execution are `VERIFICATION_REQUIRED`/`BLOCKED`, not proven end-to-end.
- In-memory sessions/rate-limit windows reset on restart; durable state awaits the DB layer.
- `DATABASE_URL` and `WHISPER_*` are parsed/configured but have no runtime consumer yet; this is
  reported rather than hidden, and no feature depending on them is marked complete.
- The brief's Telegram "Bot API 10.x" rich/ephemeral surface is fictional for the public API; only
  the real Bot API subset will be built (see §11).
- Working tree has uncommitted changes + untracked `AGENTS.md`; nothing was committed or pushed.

---

## Addendum A — Increment 3 (2026-12-20): LLM runtime + verified Python audit

This addendum is authoritative where it updates earlier sections.

### A.1 LLM tool-calling runtime — `src/llm.rs` (new), status `PARTIAL` / `VERIFICATION_REQUIRED`

Built a provider-neutral runtime, not a thin wrapper:

- `ChatProvider` trait (anti-corruption contract) + `OpenAiProvider` over the shared `reqwest::Client`
  (Bearer auth only when a key exists; HTTP status classification: `429`/`5xx` retryable,
  `401/403/400` permanent; error body truncated; key never logged). Gemini/self-hosted providers
  implement the same trait and translate the canonical `ChatRequest`/`ChatResponse`; the tool loop
  and permissions do not change.
- `LlmRuntime::run_turn`: system prompt + hot history → `schemas_for(ctx)` advertised tools →
  model call → assistant `tool_calls` recorded → **execution via `ToolDispatcher::dispatch`**
  (which re-checks owner permission; schema hiding is not the access control) → tool results fed
  back → loop until final text or bound. Invalid JSON arguments and tool execution errors are
  turned into model-visible tool messages instead of panicking or killing the turn.
- Bounds: tool-round iteration cap (`LLM_MAX_TOOL_ITERATIONS`, default 5, config-driven), per-call
  timeout (90s, dropping the future cancels the request), bounded retry with exponential backoff +
  small jitter, cooperative `CancelToken` checked between rounds/tool calls, central tool-result
  truncation (8000 chars), and accumulated `Usage` returned in `TurnOutcome`.
- Wired into composition root: `AppState.llm: Arc<LlmRuntime>`; `OpenAiProvider` shares the one HTTP
  client and the same `Arc<ToolDispatcher>` as the rest of the app.

Tests added (offline, scripted `ChatProvider`, no network): successful tool call + final answer,
tool-execution failure fed back with recovery, permanent provider failure (401, non-retryable),
invalid tool arguments rejected without dispatch, **non-owner owner-only call refused at execution
even though its schema was hidden**, owner allowed, iteration-cap stops an endless loop, and
cancellation before the turn. Live OpenAI-compatible calls remain `VERIFICATION_REQUIRED`
(`LLM_API_KEY`/base URL + un-throttled network); the runtime is constructed but not yet driven by an
inbound handler — that is the Telegram long-poll increment. Not marked `COMPLETED` end-to-end.

### A.2 Verified Python reference audit (`4rsh14/cosmagz_bot`, aiogram 3.x + aiohttp)

The legacy stack is **aiogram 3.x long-polling only** (`dispatcher.start_polling`); `app/web/webhook.py`
exists but is **not wired** (no `set_webhook`). Web/health is aiohttp (`app/web/server.py`), web UI
gated by `WEB_UI_ENABLED`; default DB is SQLite+aiosqlite (WAL) with PostgreSQL+asyncpg via
`DATABASE_URL`, Alembic + a raw SQL migration; **50 pytest files**. `app/tools/` is a symlink
(ripgrep skips it; audit used direct reads).

Confirmed legacy evidence (file-level):

- **Memory IDOR (critical, bug #5):** `app/tools/user_memory.py:69` honors an arbitrary
  `target_user_id` (caller id only the default); list/save/delete cross-user; service
  `app/memory/service.py` and repo `app/database/repositories/memories.py` key by the passed id;
  `app/memory/long_term.py:109` ownership check binds to the attacker-supplied target. Prompt-only
  mitigation. Rust must scope self-memory to the authenticated `ToolContext` user at service+repo.
- **Quota window (bug #1):** `app/subscriptions/quota.py` `_burst_key` is an epoch floor-div
  **tumbling/aligned 5h block**, not rolling; the only true sliding window is the in-process
  anti-spam `subscriptions/ratelimit.py`. Plans (`config/plans.yaml`): FREE 30 burst/100 daily/300
  weekly, PRO 100/–/700, PLUS 250/–/1050, ULTRA 500/daily null/weekly null + code bypass.
- **Approval unenforced (bug #4):** field `app/tools/base.py:90`; only `admin_bash.py:71` sets
  `requires_approval=True`; `AIService.complete` tool loop never reads it. Real bash gate is the
  in-code super-admin check.
- **Shell (bug #8):** `app/tools/admin_bash.py` uses `create_subprocess_shell` (`/bin/sh -c`, 30s,
  super-admin gated). yt-dlp/ffmpeg/vision use `create_subprocess_exec` (no shell).
- **TLS (bug #7):** `app/tools/host_status.py:109` `httpx.AsyncClient(verify=False)` for an
  LLM-supplied host; that tool is in the super-admin schema set but has **no execute-time authz**.
  Opt-in Postgres `ssl_mode=require` CERT_NONE is off by default. No `verify=False` in web auth or
  the general client. Rust keeps default TLS verification (already true).
- **Dead context budget (bug #6):** `app/bot/pipeline.py` computes `char_budget` (7000 group /
  10000 DM) then passes the raw 18000 to both `build_context` and `assemble`; the clamp is dead.
  Live cap is `plan.max_input_tokens` via `AIService._clamp_to_input_budget`.
- **Quality mismatch (bug #3):** `QUALITY_PROFILES["ULTRA"].max_height = 1080` (same as PLUS);
  README/fa/es/fr advertise "up to 4K". No 4K profile exists.
- **Docs-only:** `/ping` in README but no handler; the "Dual-engine TS/V8 + systemd/Cloudflare/D1"
  story describes surfaces largely outside the Python tree. No hardcoded secrets (README example
  contains creator id `<OWNER_TELEGRAM_ID>` + placeholder token).
- **Web chat (good reference):** OIDC authorization-code + RS256/JWKS + PKCE S256 + signed state;
  opaque 256-bit session token, only SHA-256 hash stored (`web_sessions.token_hash`), HttpOnly +
  Secure + SameSite=Lax cookie, per-session CSRF with `hmac.compare_digest`, POST logout; web calls
  the same `run_chat_pipeline(force_trigger=True)` with `chat_id=telegram_user_id` (shared brain,
  history/memory/quota). Scheduler: durable `scheduled_tasks`, 60s loop, min 15m or Iran-time daily,
  backoff 1m/1m/2m/5m, auto-cancel after 10 failures / bot-blocked.

### A.3 Test / gate update (supersedes §19 numbers)

`cargo test --offline`: **34 passed / 0 failed** (was 26; +8 `llm` runtime tests).
`cargo fmt --all -- --check`: clean. `cargo clippy --offline --all-targets -D warnings`: clean.
Still component/unit only — no live Telegram/LLM/DB/process/Docker verification.

### A.4 Environment update (supersedes §20)

`LLM_MAX_TOOL_ITERATIONS` is now consumed by `LlmRuntime` (default 5). `LLM_BASE_URL` /
`LLM_API_KEY` / `LLM_MODEL` are consumed by the constructed `OpenAiProvider`; a live model call is
`VERIFICATION_REQUIRED` (key/network) and no inbound handler drives it until the Telegram increment.
`DATABASE_URL` and `WHISPER_*` remain parsed-but-no-runtime-consumer (DB/STT not built).

### A.5 Changed files — increment 3 (uncommitted)

`src/llm.rs` (new), `src/lib.rs`, `src/config.rs`, `src/health.rs` (test field), `.env.example`,
`docs/RUST_MIGRATION_ROADMAP.md`. Increment 2 (also uncommitted): `src/tools.rs`, `src/dispatch.rs`,
`src/ratelimit.rs`, `src/health.rs`, `src/shell.rs`, `src/lib.rs`, `.env.example`. No commit/push.

### A.6 Real progress estimate (after increment 3)

Weighted Feature Matrix completion ≈ **25%** (foundation + security + tool/AI-runtime library +
health/ops + tests are green and wired in the composition root). End-to-end user-visible value is
lower (~10–15%): the bot still cannot receive Telegram messages or persist across restart, and
memory/quota/web/scheduler/media/most tools/admin/approval/encryption/audit are `NOT_IMPLEMENTED`.

---

## Addendum B — Increment 4 (2026-12-21): PostgreSQL persistence layer — `PARTIAL` / `VERIFICATION_REQUIRED`

### B.1 What was actually implemented (offline-verified code)

- **Dependency / build mode:** `sqlx = 0.8.6` added with `default-features = false`, features
  `postgres`, `runtime-tokio-rustls`, `chrono`, `json`, `macros`, `migrate` (matches the existing
  ring/rustls stack; no `any`/mysql/sqlite). Runtime queries only (`sqlx::query/query_as/query_scalar`),
  no compile-time `query!` macro and no `.sqlx/` offline cache. `MIGRATOR = sqlx::migrate!("./migrations")`
  embeds SQL and does not require a live DB at compile time.
- **Versioned migration `migrations/0001_init.sql`:** `users`, `groups`, `conversations`, `messages`,
  `usage_records`; `BIGINT`/`BIGSERIAL` PKs/Telegram ids, `TIMESTAMPTZ`, `JSONB`; FKs
  (`messages.conversation_id -> conversations ON DELETE CASCADE`, sender/user/group refs `ON DELETE SET NULL`);
  indexes; idempotency via partial unique indexes `uq_messages_external (conversation_id, external_message_id) WHERE NOT NULL`
  and `uq_messages_tool_call (conversation_id, tool_call_id) WHERE NOT NULL`; role/status/platform CHECK constraints.
  Deterministic ordering is by monotonic message `id` (BIGSERIAL), never HashMap/wall-clock arrival.
- **DB module (`src/db/`):** `mod.rs` (`Database` connect/ping/close, `MIGRATOR`, `DbError`),
  `models.rs` (FromRow rows), `repositories.rs` (`UserRepository`, `GroupRepository`, `ConversationRepository`,
  `MessageRepository`, `UsageRepository`; no SQL outside this module), `service.rs` (`PersistenceService`
  + `TurnPersistence`; hydrates session cache, records inbound idempotently, commits turn transcript+usage
  in one transaction, touches conversation), `live_tests.rs` (`#[ignore]` real-Postgres suite).
- **Wiring:** `Config` gained `DATABASE_MAX_CONNECTIONS` (default 10) and `DATABASE_CONNECT_TIMEOUT_SECS` (default 10)
  plus `validate_database_url()` (accepts only `postgres://`/`postgresql://`, never echoes secrets).
  `AppState` carries `db: Option<Database>` and `persistence: Option<Arc<PersistenceService>>`.
  `run()` validates URL, connects + runs migrations, sets readiness via `HealthState::set_db`, spawns a 30s
  `SELECT 1` probe, and closes the pool on shutdown. Invalid/missing/unreachable DB => process still boots,
  `/health` liveness stays 200, `/ready` stays 503 (degraded) — DB is not a hard boot secret.
- **Session/LLM integration (minimal):** `SessionStore::replace_history()` added (cache hydration; SessionStore
  remains hot context, DB is source of truth). `TurnOutcome` extended with `provider/model/duration_ms/transcript`;
  `ChatProvider::name()` added; `OpenAiProvider` reports `"openai-compatible"`. No DB logic in provider/runtime.
- **`.env.example`** documents DB pool/timeout and degraded-readiness behavior.

### B.2 Tests / gates (offline)

- `cargo test --offline`: **38 passed; 0 failed; 3 ignored** (lib). +4 over increment 3:
  `config::tests::database_url_validation`, `db::tests::embedded_migrations_are_versioned`,
  `db::tests::init_sql_creates_required_schema`, `db::service::tests::turn_outcome_maps_to_persistence`.
  The 3 ignored tests are the real PostgreSQL suite (`db::live_tests::*`).
- `cargo fmt --all -- --check`: clean.
- `cargo clippy --offline --all-targets --all-features -- -D warnings`: clean.

### B.3 Explicitly `VERIFICATION_REQUIRED` / `BLOCKED` (not claimed)

- **Live PostgreSQL integration (3 `#[ignore]` tests): NOT RUN.** `TEST_DATABASE_URL`/`DATABASE_URL` not set
  and no local PostgreSQL/`psql`/`pg_isready` service available in this environment. The tests cover:
  user+conversation+message+usage roundtrip, idempotent duplicate external message, tool-call/result persistence,
  session hydration after restart, and transaction rollback / connection error. They must be run against a real
  Postgres (`cargo test --offline -- --ignored` with `TEST_DATABASE_URL`) before claiming DB compatibility.
- **Migrations on a real DB / restart recovery / lost-update under concurrency:** `VERIFICATION_REQUIRED`.
- **Docker image build/run and Render deploy:** `VERIFICATION_REQUIRED` (not run this session).
- **Windows full-target offline fetch/build:** blocked by missing cached `windows-sys v0.61.2` (Windows-only
  dependency in the sqlx tree); Linux host build/test/clippy are green. Windows is not the deployment target,
  so this does not block Linux development, but it is recorded.
- Mock/SQLite were **not** used as PostgreSQL proof.

### B.4 Status discipline

- PostgreSQL persistence = **`PARTIAL`** (real code + offline gates green; live DB proof missing).
- Memory / Subscription / Scheduler / Telegram = **`NOT_IMPLEMENTED`** (unchanged).
- Weighted completion remains roughly **~28%** (DB layer landed, not end-to-end proven); end-to-end user-visible
  value remains **~10–15%** until Telegram long polling + a real DB are connected.

### B.5 Changed files — increment 4 (uncommitted)

New: `migrations/0001_init.sql`, `src/db/mod.rs`, `src/db/models.rs`, `src/db/repositories.rs`,
`src/db/service.rs`, `src/db/live_tests.rs`. Modified: `Cargo.toml`, `Cargo.lock`, `src/lib.rs`,
`src/config.rs`, `src/session.rs`, `src/llm.rs`, `src/health.rs`, `.env.example`, `docs/RUST_MIGRATION_ROADMAP.md`.
No commit/push.
