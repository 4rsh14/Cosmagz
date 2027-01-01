-- 0002_telegram_inbox.sql: durable Telegram update inbox for restart-safe dedup.

CREATE TABLE IF NOT EXISTS telegram_updates (
    id          BIGSERIAL PRIMARY KEY,
    platform    TEXT NOT NULL DEFAULT 'telegram',
    update_id   BIGINT NOT NULL,
    payload     JSONB NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'processing', 'completed', 'failed')),
    attempts    INTEGER NOT NULL DEFAULT 0,
    last_error  TEXT,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at TIMESTAMPTZ,
    UNIQUE (platform, update_id)
);

CREATE INDEX IF NOT EXISTS idx_telegram_updates_status_received
    ON telegram_updates(status, received_at);
