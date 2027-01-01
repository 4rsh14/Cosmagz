import { CreateMessageInput, Message, MessageRow, MessageType } from "../types";
import { DatabaseError } from "../errors";

export interface MessageRepository {
  add(data: CreateMessageInput): Promise<Message | null>;
  getRecent(chatId: number, limit: number): Promise<Message[]>;
  getByTelegramIds(
    chatId: number,
    messageIds: number[]
  ): Promise<Map<number, Message>>;
  pruneKeepLatest(chatId: number, keep: number): Promise<number>;
  pruneAllChats(keepPerChat: number): Promise<number>;
  getRecentByUser(
    chatId: number,
    telegramUserId: number,
    limit: number
  ): Promise<Message[]>;
  countAll(): Promise<number>;
  topActiveGroups(
    limit?: number
  ): Promise<Array<{ chatId: number; messages: number }>>;
}

export function mapMessageRow(row: MessageRow): Message {
  let parsedMeta: Record<string, unknown> = {};
  if (row.meta) {
    try {
      parsedMeta = JSON.parse(row.meta);
    } catch {
      parsedMeta = {};
    }
  }

  return {
    id: row.id,
    chatId: row.chat_id,
    telegramMessageId: row.telegram_message_id,
    telegramUserId: row.telegram_user_id,
    username: row.username,
    displayName: row.display_name,
    text: row.text,
    sentAt: row.sent_at,
    replyToMessageId: row.reply_to_message_id,
    messageType: (row.message_type as MessageType) || "text",
    meta: parsedMeta,
  };
}

export class D1MessageRepository implements MessageRepository {
  constructor(private readonly db: D1Database) {}

  async add(data: CreateMessageInput): Promise<Message | null> {
    const sentAt = data.sentAt || new Date().toISOString();
    const metaStr = JSON.stringify(data.meta || {});
    const msgType = data.messageType || "text";

    try {
      const res = await this.db
        .prepare(
          `INSERT INTO messages (
            chat_id, telegram_message_id, telegram_user_id, username,
            display_name, text, sent_at, reply_to_message_id,
            message_type, meta
          ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)
          ON CONFLICT (chat_id, telegram_message_id) DO NOTHING`
        )
        .bind(
          data.chatId,
          data.telegramMessageId,
          data.telegramUserId ?? null,
          data.username ?? null,
          data.displayName ?? null,
          data.text ?? null,
          sentAt,
          data.replyToMessageId ?? null,
          msgType,
          metaStr
        )
        .run();

      if ((res.meta.changes ?? 0) === 0) {
        // Conflict / duplicate message already recorded
        return null;
      }

      const row = await this.db
        .prepare(
          "SELECT * FROM messages WHERE chat_id = ?1 AND telegram_message_id = ?2"
        )
        .bind(data.chatId, data.telegramMessageId)
        .first<MessageRow>();

      return row ? mapMessageRow(row) : null;
    } catch (err) {
      throw new DatabaseError(
        `Failed to add message ${data.telegramMessageId} for chat ${data.chatId}`,
        err
      );
    }
  }

  async getRecent(chatId: number, limit: number): Promise<Message[]> {
    try {
      const res = await this.db
        .prepare(
          "SELECT * FROM messages WHERE chat_id = ?1 ORDER BY id DESC LIMIT ?2"
        )
        .bind(chatId, limit)
        .all<MessageRow>();

      // Invert reverse order to return chronological messages
      return res.results.map(mapMessageRow).reverse();
    } catch (err) {
      throw new DatabaseError(
        `Failed to get recent messages for chat ${chatId}`,
        err
      );
    }
  }

  async getByTelegramIds(
    chatId: number,
    messageIds: number[]
  ): Promise<Map<number, Message>> {
    const result = new Map<number, Message>();
    if (!messageIds.length) return result;

    try {
      const placeholders = messageIds.map((_, i) => `?${i + 2}`).join(", ");
      const query = `SELECT * FROM messages WHERE chat_id = ?1 AND telegram_message_id IN (${placeholders})`;

      const res = await this.db
        .prepare(query)
        .bind(chatId, ...messageIds)
        .all<MessageRow>();

      for (const row of res.results) {
        result.set(row.telegram_message_id, mapMessageRow(row));
      }
      return result;
    } catch (err) {
      throw new DatabaseError(
        `Failed to get messages by telegram IDs for chat ${chatId}`,
        err
      );
    }
  }

  async pruneKeepLatest(chatId: number, keep: number): Promise<number> {
    try {
      const res = await this.db
        .prepare(
          `DELETE FROM messages
           WHERE chat_id = ?1 AND id NOT IN (
             SELECT id FROM messages WHERE chat_id = ?1 ORDER BY id DESC LIMIT ?2
           )`
        )
        .bind(chatId, keep)
        .run();

      return res.meta.changes ?? 0;
    } catch (err) {
      throw new DatabaseError(
        `Failed to prune messages for chat ${chatId}`,
        err
      );
    }
  }

  async pruneAllChats(keepPerChat: number): Promise<number> {
    try {
      const res = await this.db
        .prepare("SELECT DISTINCT chat_id FROM messages")
        .all<{ chat_id: number }>();

      let totalPruned = 0;
      for (const row of res.results) {
        totalPruned += await this.pruneKeepLatest(row.chat_id, keepPerChat);
      }
      return totalPruned;
    } catch (err) {
      throw new DatabaseError("Failed to prune_all_chats", err);
    }
  }

  async getRecentByUser(
    chatId: number,
    telegramUserId: number,
    limit: number
  ): Promise<Message[]> {
    try {
      const res = await this.db
        .prepare(
          `SELECT * FROM messages
           WHERE chat_id = ?1 AND telegram_user_id = ?2
           ORDER BY id DESC LIMIT ?3`
        )
        .bind(chatId, telegramUserId, limit)
        .all<MessageRow>();

      // Invert reverse order to return chronological messages
      return res.results.map(mapMessageRow).reverse();
    } catch (err) {
      throw new DatabaseError(
        `Failed to get messages by user ${telegramUserId} in chat ${chatId}`,
        err
      );
    }
  }

  async countAll(): Promise<number> {
    try {
      const row = await this.db
        .prepare("SELECT count(id) as cnt FROM messages")
        .first<{ cnt: number }>();
      return row?.cnt ?? 0;
    } catch (err) {
      throw new DatabaseError("Failed to count_all messages", err);
    }
  }

  async topActiveGroups(
    limit = 10
  ): Promise<Array<{ chatId: number; messages: number }>> {
    try {
      const res = await this.db
        .prepare(
          `SELECT chat_id, count(id) as messages
           FROM messages
           GROUP BY chat_id
           ORDER BY count(id) DESC
           LIMIT ?1`
        )
        .bind(limit)
        .all<{ chat_id: number; messages: number }>();

      return res.results.map((r) => ({
        chatId: r.chat_id,
        messages: r.messages,
      }));
    } catch (err) {
      throw new DatabaseError("Failed to get top_active_groups", err);
    }
  }
}
