import { Group, GroupRow } from "../types";
import { ConstraintViolationError, DatabaseError } from "../errors";

export interface GroupRepository {
  getByChatId(chatId: number): Promise<Group | null>;
  getById(id: number): Promise<Group | null>;
  upsert(
    chatId: number,
    data?: { title?: string | null; type?: string }
  ): Promise<{ group: Group; created: boolean }>;
  setEnabled(id: number, enabled: boolean): Promise<void>;
  setContextLimit(id: number, limit: number | null): Promise<void>;
  updateSettings(id: number, settings: Record<string, unknown>): Promise<void>;
  countAll(): Promise<number>;
}

export function mapGroupRow(row: GroupRow): Group {
  let parsedSettings: Record<string, unknown> = {};
  if (row.settings) {
    try {
      parsedSettings = JSON.parse(row.settings);
    } catch {
      parsedSettings = {};
    }
  }

  return {
    id: row.id,
    telegramChatId: row.telegram_chat_id,
    title: row.title,
    type: row.type || "group",
    createdAt: row.created_at,
    updatedAt: row.updated_at,
    settings: parsedSettings,
    contextLimit: row.context_limit,
    botEnabled: Boolean(row.bot_enabled),
  };
}

export class D1GroupRepository implements GroupRepository {
  constructor(private readonly db: D1Database) {}

  async getByChatId(chatId: number): Promise<Group | null> {
    try {
      const row = await this.db
        .prepare("SELECT * FROM groups WHERE telegram_chat_id = ?1")
        .bind(chatId)
        .first<GroupRow>();
      return row ? mapGroupRow(row) : null;
    } catch (err) {
      throw new DatabaseError(`Failed to fetch group by chat_id ${chatId}`, err);
    }
  }

  async getById(id: number): Promise<Group | null> {
    try {
      const row = await this.db
        .prepare("SELECT * FROM groups WHERE id = ?1")
        .bind(id)
        .first<GroupRow>();
      return row ? mapGroupRow(row) : null;
    } catch (err) {
      throw new DatabaseError(`Failed to fetch group by id ${id}`, err);
    }
  }

  async upsert(
    chatId: number,
    data?: { title?: string | null; type?: string }
  ): Promise<{ group: Group; created: boolean }> {
    const existing = await this.getByChatId(chatId);
    const now = new Date().toISOString();

    if (existing) {
      const newTitle = data?.title !== undefined ? data.title : existing.title;
      const newType = data?.type !== undefined ? data.type : existing.type;

      if (newTitle !== existing.title || newType !== existing.type) {
        await this.db
          .prepare(
            "UPDATE groups SET title = ?1, type = ?2, updated_at = ?3 WHERE id = ?4"
          )
          .bind(newTitle, newType, now, existing.id)
          .run();

        const updated = await this.getById(existing.id);
        return { group: updated || existing, created: false };
      }

      return { group: existing, created: false };
    }

    try {
      const res = await this.db
        .prepare(
          `INSERT INTO groups (
            telegram_chat_id, title, type, created_at, updated_at,
            settings, context_limit, bot_enabled
          ) VALUES (?1, ?2, ?3, ?4, ?5, '{}', NULL, 1)`
        )
        .bind(
          chatId,
          data?.title ?? null,
          data?.type || "group",
          now,
          now
        )
        .run();

      const newId = res.meta.last_row_id;
      const createdGroup = await this.getById(newId);
      if (!createdGroup) {
        throw new DatabaseError(`Group created with id ${newId} but failed to re-fetch`);
      }
      return { group: createdGroup, created: true };
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      if (msg.includes("UNIQUE constraint failed")) {
        // Race condition: concurrent insert
        const fallback = await this.getByChatId(chatId);
        if (fallback) return { group: fallback, created: false };
        throw new ConstraintViolationError(`Group with chat_id ${chatId} already exists`, err);
      }
      throw new DatabaseError(`Failed to upsert group ${chatId}`, err);
    }
  }

  async setEnabled(id: number, enabled: boolean): Promise<void> {
    const now = new Date().toISOString();
    try {
      await this.db
        .prepare("UPDATE groups SET bot_enabled = ?1, updated_at = ?2 WHERE id = ?3")
        .bind(enabled ? 1 : 0, now, id)
        .run();
    } catch (err) {
      throw new DatabaseError(`Failed to set_enabled for group ${id}`, err);
    }
  }

  async setContextLimit(id: number, limit: number | null): Promise<void> {
    const now = new Date().toISOString();
    try {
      await this.db
        .prepare("UPDATE groups SET context_limit = ?1, updated_at = ?2 WHERE id = ?3")
        .bind(limit, now, id)
        .run();
    } catch (err) {
      throw new DatabaseError(`Failed to set_context_limit for group ${id}`, err);
    }
  }

  async updateSettings(
    id: number,
    settings: Record<string, unknown>
  ): Promise<void> {
    const now = new Date().toISOString();
    try {
      await this.db
        .prepare("UPDATE groups SET settings = ?1, updated_at = ?2 WHERE id = ?3")
        .bind(JSON.stringify(settings), now, id)
        .run();
    } catch (err) {
      throw new DatabaseError(`Failed to update_settings for group ${id}`, err);
    }
  }

  async countAll(): Promise<number> {
    try {
      const row = await this.db
        .prepare("SELECT count(id) as cnt FROM groups")
        .first<{ cnt: number }>();
      return row?.cnt ?? 0;
    } catch (err) {
      throw new DatabaseError("Failed to count_all groups", err);
    }
  }
}
