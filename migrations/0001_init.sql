-- 0001_init.sql: initial Cosmags PostgreSQL persistence schema.
--
-- Conventions (matching the Rust mandate):
--   * Telegram/external integer ids use BIGINT (BIGSERIAL for surrogate PKs).
--   * All timestamps are TIMESTAMPTZ (UTC in the application).
--   * Structured/semi-structured data is JSONB.
--   * Foreign keys preserve referential integrity; messages cascade with their
--     conversation, user/group deletions are SET NULL (audit history survives).
--
-- This file is versioned and embedded by `sqlx::migrate!("./migrations")`; the
-- migrator records it in `_sqlx_migrations` with a checksum. It is written to be
-- idempotent (IF NOT EXISTS) so it is safe to inspect/re-run manually, though the
-- migrator tracks applied versions authoritatively.

-- ---------------------------------------------------------------------------
-- users
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id            BIGSERIAL PRIMARY KEY,
    telegram_id   BIGINT UNIQUE,
    username      TEXT,
    display_name  TEXT,
    status        TEXT NOT NULL DEFAULT 'active'
                  CHECK (status IN ('active', 'banned', 'disabled')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- groups (Telegram groups / supergroups / channels)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS groups (
    id               BIGSERIAL PRIMARY KEY,
    telegram_chat_id BIGINT NOT NULL UNIQUE,
    title            TEXT,
    group_type       TEXT NOT NULL DEFAULT 'group'
                     CHECK (group_type IN ('group', 'supergroup', 'channel', 'private')),
    is_active        BOOLEAN NOT NULL DEFAULT true,
    settings         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- conversations: one durable thread per (platform, external chat id).
-- A private chat has a user; a group chat has a group; both are nullable so a
-- thread can exist before the linked row is fully populated.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS conversations (
    id               BIGSERIAL PRIMARY KEY,
    platform         TEXT NOT NULL DEFAULT 'telegram'
                     CHECK (platform IN ('telegram', 'web')),
    external_chat_id TEXT NOT NULL,
    user_id          BIGINT REFERENCES users(id) ON DELETE SET NULL,
    group_id         BIGINT REFERENCES groups(id) ON DELETE SET NULL,
    status           TEXT NOT NULL DEFAULT 'active'
                     CHECK (status IN ('active', 'archived')),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (platform, external_chat_id)
);
CREATE INDEX IF NOT EXISTS idx_conversations_user  ON conversations(user_id);
CREATE INDEX IF NOT EXISTS idx_conversations_group ON conversations(group_id);

-- ---------------------------------------------------------------------------
-- messages: every conversational/tool/system row.
-- Ordering is by monotonic BIGSERIAL `id` (stable, not HashMap/clock order).
-- Idempotency:
--   * inbound Telegram messages are deduped by (conversation, external id);
--   * tool results are deduped by (conversation, tool_call_id).
-- Both are partial unique indexes so NULLs (assistant/tool rows without an
-- external message id, or non-tool rows without a tool call id) do not collide.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS messages (
    id                  BIGSERIAL PRIMARY KEY,
    conversation_id     BIGINT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    external_message_id BIGINT,
    sender_user_id      BIGINT REFERENCES users(id) ON DELETE SET NULL,
    role                TEXT NOT NULL
                        CHECK (role IN ('system', 'user', 'assistant', 'tool')),
    content             TEXT NOT NULL DEFAULT '',
    tool_call_id        TEXT,
    tool_name           TEXT,
    metadata            JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_messages_conv_id
    ON messages(conversation_id, id);

CREATE UNIQUE INDEX IF NOT EXISTS uq_messages_external
    ON messages(conversation_id, external_message_id)
    WHERE external_message_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_messages_tool_call
    ON messages(conversation_id, tool_call_id)
    WHERE tool_call_id IS NOT NULL;

-- ---------------------------------------------------------------------------
-- usage_records: per-turn LLM token/cost telemetry.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS usage_records (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT REFERENCES users(id) ON DELETE SET NULL,
    conversation_id BIGINT REFERENCES conversations(id) ON DELETE SET NULL,
    provider        TEXT NOT NULL,
    model           TEXT NOT NULL,
    input_tokens    BIGINT NOT NULL DEFAULT 0,
    output_tokens   BIGINT NOT NULL DEFAULT 0,
    total_tokens    BIGINT NOT NULL DEFAULT 0,
    duration_ms     BIGINT,
    status          TEXT NOT NULL DEFAULT 'ok'
                    CHECK (status IN ('ok', 'error')),
    error_code      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_usage_user_created ON usage_records(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_usage_conv_created ON usage_records(conversation_id, created_at);
CREATE INDEX IF NOT EXISTS idx_usage_created      ON usage_records(created_at);
