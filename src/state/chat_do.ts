import { DurableObject } from "cloudflare:workers";

export interface ContextMessage {
  id: number;
  telegramMessageId: number;
  role: string;
  senderId?: number;
  displayName?: string;
  text: string;
  sentAt: string;
}

export interface RateLimitCheck {
  allowed: boolean;
  remaining: number;
  resetMs: number;
}

export class ChatDO<Env = unknown> extends DurableObject<Env> {
  private requestTimestamps: number[] = [];

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    this.ctx.blockConcurrencyWhile(async () => {
      this.ctx.storage.sql.exec(`
        CREATE TABLE IF NOT EXISTS messages (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          telegram_message_id INTEGER NOT NULL UNIQUE,
          role TEXT NOT NULL,
          sender_id INTEGER,
          display_name TEXT,
          text TEXT NOT NULL,
          sent_at TEXT NOT NULL
        )
      `);
    });
  }

  ping(): boolean {
    return true;
  }

  checkRateLimit(limit = 20, windowMs = 60000): RateLimitCheck {
    const now = Date.now();
    this.requestTimestamps = this.requestTimestamps.filter((ts) => now - ts < windowMs);
    if (this.requestTimestamps.length >= limit) {
      const oldest = this.requestTimestamps[0];
      return { allowed: false, remaining: 0, resetMs: windowMs - (now - oldest) };
    }
    this.requestTimestamps.push(now);
    return { allowed: true, remaining: limit - this.requestTimestamps.length, resetMs: windowMs };
  }

  recordMessage(
    msg: {
      telegramMessageId: number;
      role: string;
      senderId?: number;
      displayName?: string;
      text: string;
      sentAt: string;
    },
    capacity = 50
  ): void {
    this.ctx.storage.sql.exec(
      `INSERT OR REPLACE INTO messages (telegram_message_id, role, sender_id, display_name, text, sent_at)
       VALUES (?, ?, ?, ?, ?, ?)`,
      msg.telegramMessageId,
      msg.role,
      msg.senderId ?? null,
      msg.displayName ?? null,
      msg.text,
      msg.sentAt
    );
    this.ctx.storage.sql.exec(
      `DELETE FROM messages WHERE id NOT IN (
        SELECT id FROM messages ORDER BY id DESC LIMIT ?
      )`,
      capacity
    );
  }

  getRecentMessages(limit = 50): ContextMessage[] {
    const cursor = this.ctx.storage.sql.exec<{
      id: number;
      telegramMessageId: number;
      role: string;
      senderId: number | null;
      displayName: string | null;
      text: string;
      sentAt: string;
    }>(
      `SELECT id, telegram_message_id as telegramMessageId, role, sender_id as senderId, display_name as displayName, text, sent_at as sentAt
       FROM messages ORDER BY id DESC LIMIT ?`,
      limit
    );
    return cursor.toArray().reverse().map((row) => ({
      ...row,
      senderId: row.senderId ?? undefined,
      displayName: row.displayName ?? undefined,
    }));
  }
}
