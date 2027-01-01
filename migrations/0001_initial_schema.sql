PRAGMA foreign_keys = ON;

-- 1. Users table
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_user_id INTEGER NOT NULL,
    username TEXT,
    first_name TEXT,
    last_name TEXT,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    subscription_tier TEXT NOT NULL DEFAULT 'FREE',
    subscription_expires_at TEXT,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    settings TEXT NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_users_telegram_user_id ON users (telegram_user_id);

-- 2. Groups table
CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_chat_id INTEGER NOT NULL,
    title TEXT,
    type TEXT NOT NULL DEFAULT 'group',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    settings TEXT NOT NULL DEFAULT '{}',
    context_limit INTEGER,
    bot_enabled INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_groups_telegram_chat_id ON groups (telegram_chat_id);

-- 3. Messages table
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    telegram_message_id INTEGER NOT NULL,
    telegram_user_id INTEGER,
    username TEXT,
    display_name TEXT,
    text TEXT,
    sent_at TEXT NOT NULL,
    reply_to_message_id INTEGER,
    message_type TEXT NOT NULL DEFAULT 'text',
    meta TEXT NOT NULL DEFAULT '{}',
    CONSTRAINT uq_messages_chat_tg_message UNIQUE (chat_id, telegram_message_id)
);
CREATE INDEX IF NOT EXISTS ix_messages_chat_id ON messages (chat_id);
CREATE INDEX IF NOT EXISTS ix_messages_chat_id_id ON messages (chat_id, id);

-- 4. Long-Term Memories table
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    owner_id INTEGER,
    content TEXT NOT NULL,
    memory_key TEXT,
    importance REAL NOT NULL DEFAULT 0.5,
    source TEXT NOT NULL DEFAULT 'auto',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_memories_scope_owner_active ON memories (scope, owner_id, active);

-- 5. Usage Records table
CREATE TABLE IF NOT EXISTS usage_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    period_type TEXT NOT NULL,
    period_key TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    CONSTRAINT fk_usage_records_user_id_users FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    CONSTRAINT uq_usage_user_period UNIQUE (user_id, period_type, period_key)
);
CREATE INDEX IF NOT EXISTS ix_usage_records_user_id ON usage_records (user_id);
CREATE INDEX IF NOT EXISTS ix_usage_user_period ON usage_records (user_id, period_type, period_key);

-- 6. Admin Audit Actions table
CREATE TABLE IF NOT EXISTS admin_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_telegram_id INTEGER NOT NULL,
    target_user_id INTEGER,
    action TEXT NOT NULL,
    previous_value TEXT,
    new_value TEXT,
    details TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_admin_actions_admin_telegram_id ON admin_actions (admin_telegram_id);
CREATE INDEX IF NOT EXISTS ix_admin_actions_target_user_id ON admin_actions (target_user_id);

-- 7. Request Telemetry Logs table
CREATE TABLE IF NOT EXISTS request_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id TEXT NOT NULL,
    user_telegram_id INTEGER,
    chat_id INTEGER,
    provider TEXT,
    model TEXT,
    latency_ms INTEGER,
    tokens_in INTEGER,
    tokens_out INTEGER,
    success INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_request_logs_created_at ON request_logs (created_at);
