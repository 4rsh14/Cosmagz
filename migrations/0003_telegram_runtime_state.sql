-- 0003_telegram_runtime_state.sql: durable poll offset + inbox lease/outbox.

CREATE TABLE IF NOT EXISTS telegram_poll_state (
    platform    TEXT PRIMARY KEY,
    next_offset BIGINT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE telegram_updates
    ADD COLUMN IF NOT EXISTS locked_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_telegram_updates_lease
    ON telegram_updates(status, lease_expires_at);

CREATE TABLE IF NOT EXISTS telegram_outbox (
    id                   BIGSERIAL PRIMARY KEY,
    chat_id              BIGINT NOT NULL,
    reply_to_message_id  BIGINT,
    text                 TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'pending'
                         CHECK (status IN ('pending', 'sending', 'sent', 'failed')),
    attempts             INTEGER NOT NULL DEFAULT 0,
    last_error           TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at              TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_telegram_outbox_status_created
    ON telegram_outbox(status, created_at);
