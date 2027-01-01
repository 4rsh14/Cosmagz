# Cosmags Task Ledger

Last updated: 2026-12-21 (no commit/push).

## Checkpoint 1-3 (green, offline)
- Core config/identity/session/ratelimit/tools/dispatch/shell/health/LLM runtime: **DONE (offline)**.
- Gate: 34 tests pass (end of CP3), fmt/clippy clean.

## Checkpoint 4 — PostgreSQL persistence (`PARTIAL`)
- **DONE (offline):** sqlx 0.8.6 (postgres/runtime-tokio-rustls, runtime queries only), `migrations/0001_init.sql`, `src/db/{mod,models,repositories,service,live_tests}.rs`, config/db URL validation, AppState pool+PersistenceService wiring, readiness probe + graceful close, SessionStore `replace_history`, `TurnOutcome` persistence metadata/transcript.
- **GATE (offline):** `cargo test --offline` 38 passed / 0 failed / 3 ignored; `cargo fmt --all -- --check` clean; `cargo clippy --offline --all-targets --all-features -- -D warnings` clean.
- **VERIFICATION_REQUIRED / BLOCKED:** 3 real-Postgres tests (`#[ignore]`) NOT RUN — no `TEST_DATABASE_URL`/local PostgreSQL service. Real migration apply on live DB, restart recovery under real DB, Docker image build/run, Render deploy unverified. Windows full offline fetch blocked by missing cached `windows-sys v0.61.2` (Windows-only dep; Linux target green) — not a Linux blocker.
- **NOT_IMPLEMENTED (unchanged):** Memory, Subscription/Quota engine, Telegram runtime, Web, Scheduler, Media/STT/TTS, most tools.

## Checkpoint 5 — Telegram runtime (in progress)
- **TARGET:** raw-reqwest Telegram Bot API client + long polling + durable inbox/dedup + trigger detection + chat service wired to LlmRuntime/PersistenceService/SessionStore/RateLimiter.
- **SCOPE OUT (this checkpoint):** Memory extraction, Subscription, Quota engine, Web chat, Scheduler, Media downloader, STT/TTS, Image generation.
- **STATUS:** implementation in progress; live Telegram/network/Postgres verification remains VERIFICATION_REQUIRED.

## Checkpoint 5A — Telegram runtime integration/reliability (`PARTIAL`)
- **DONE (offline):** clippy/fmt/test green. `TelegramRuntime` wired into `run()` (getMe auth, start poll task, shutdown watch, health set/clear). `TelegramClient` injectable base URL. Migrations `0002_telegram_inbox.sql`, `0003_telegram_runtime_state.sql` (offset table + inbox lease columns + outbox table schema). Trigger normalization + UTF-16 entity mention/text_mention handling + tests (private/ask/ask@bot/mention entity/text_mention/reply/Persian/ZWNJ/emoji offset).
- **PARTIAL / NOT DONE:** offset load/save helpers exist and poll loop now persists batch+offset atomically before drain (DB mode) and loads offset on startup, but no crash/mock proof; inbox has atomic claim SQL + retry/backoff/dead-letter marking helpers, but no concurrent/restart integration proof; outbox is schema-only (no worker/transactional enqueue); no mock HTTP integration suite / full-path mock test; health not updated beyond poll error/start/shutdown; business logic not split into separate ChatService.
- **VERIFICATION_REQUIRED / BLOCKED:** live Telegram token/network, real Postgres integration (`#[ignore]` still), Docker/Render, Windows full offline build.

## Checkpoint 5B — Durable Telegram ingestion (`PARTIAL`)
- **DONE (offline code):** `UpdateInbox::persist_batch_and_offset()` (single tx: insert updates ON CONFLICT DO NOTHING + upsert next_offset), startup offset load, poll loop order in DB mode = getUpdates -> persist batch+offset tx -> drain inbox (offset not advanced on persist failure). `claim_next()` atomic claim (`FOR UPDATE SKIP LOCKED`) with lease/attempt increment and recovery of expired processing / retryable failed. `mark_failed()` applies retry backoff or dead-letter. `UpdateProcessor` trait + `TelegramRuntime` impl. Process-level single-poller guard via Postgres advisory lock (best-effort). Unit tests added: next_offset calc/empty, backoff cap, dead-letter threshold. Gates: `cargo fmt --all -- --check`, `cargo clippy --offline --all-targets --all-features -- -D warnings`, `cargo test --offline` = **50 passed, 0 failed, 3 ignored**.
- **NOT DONE / PARTIAL:** no mock HTTP tests for getUpdates/retry_after/repeated batch; no Postgres integration tests proving tx rollback/atomic claim/concurrent claim/lease recovery/restart recovery/completed protection (only SQL code exists); no single-poller multi-process test; outbox not implemented (explicitly out of scope). 
- **VERIFICATION_REQUIRED / BLOCKED:** real Postgres + `TEST_DATABASE_URL` for inbox/offset SQL behavior; live Telegram token/network; Docker/Render; Windows offline full build (missing cached windows-only dep).
