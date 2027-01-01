import {
  CreateMemoryInput,
  Memory,
  MemoryRow,
  MemoryScope,
  MemorySource,
  UpdateMemoryInput,
} from "../types";
import { DatabaseError } from "../errors";

export interface MemoryRepository {
  create(data: CreateMemoryInput): Promise<Memory>;
  getById(id: number): Promise<Memory | null>;
  listActive(scope: MemoryScope, ownerId?: number | null): Promise<Memory[]>;
  updateContent(id: number, data: UpdateMemoryInput): Promise<Memory | null>;
  softDelete(id: number): Promise<boolean>;
  softDeleteMany(ids: number[]): Promise<number>;
  deleteAll(scope: MemoryScope, ownerId?: number | null): Promise<number>;
  countActive(scope: MemoryScope, ownerId?: number | null): Promise<number>;
  countAllByScope(): Promise<Record<string, number>>;
  findByKeys(
    scope: MemoryScope,
    ownerId: number | null,
    keys: string[]
  ): Promise<Map<string, Memory>>;
  allActiveForOwnerScopes(
    telegramUserId: number,
    chatId: number | null
  ): Promise<Memory[]>;
  softDeleteOwned(telegramUserId: number, memoryId: number): Promise<boolean>;
  evictLowestImportanceAuto(telegramUserId: number): Promise<Memory | null>;
}

export function mapMemoryRow(row: MemoryRow): Memory {
  return {
    id: row.id,
    scope: (row.scope?.toUpperCase() as MemoryScope) || "USER",
    ownerId: row.owner_id,
    content: row.content,
    memoryKey: row.memory_key,
    importance: row.importance,
    source: (row.source as MemorySource) || "auto",
    active: Boolean(row.active),
    createdAt: row.created_at,
    updatedAt: row.updated_at,
  };
}

export class D1MemoryRepository implements MemoryRepository {
  constructor(private readonly db: D1Database) {}

  async create(data: CreateMemoryInput): Promise<Memory> {
    const now = new Date().toISOString();
    const importance = Math.max(0.0, Math.min(1.0, data.importance ?? 0.5));
    const source = data.source || "auto";
    const ownerId = data.scope === "GLOBAL" ? null : (data.ownerId ?? null);

    try {
      const res = await this.db
        .prepare(
          `INSERT INTO memories (
            scope, owner_id, content, memory_key, importance, source, active, created_at, updated_at
          ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, 1, ?7, ?8)`
        )
        .bind(
          data.scope,
          ownerId,
          data.content,
          data.memoryKey ?? null,
          importance,
          source,
          now,
          now
        )
        .run();

      const newId = res.meta.last_row_id;
      const mem = await this.getById(newId);
      if (!mem) {
        throw new DatabaseError(`Memory created with id ${newId} but failed to re-fetch`);
      }
      return mem;
    } catch (err) {
      throw new DatabaseError("Failed to create memory", err);
    }
  }

  async getById(id: number): Promise<Memory | null> {
    try {
      const row = await this.db
        .prepare("SELECT * FROM memories WHERE id = ?1")
        .bind(id)
        .first<MemoryRow>();

      return row ? mapMemoryRow(row) : null;
    } catch (err) {
      throw new DatabaseError(`Failed to fetch memory ${id}`, err);
    }
  }

  async listActive(scope: MemoryScope, ownerId?: number | null): Promise<Memory[]> {
    try {
      let res: D1Result<MemoryRow>;
      if (scope === "GLOBAL" || ownerId === null || ownerId === undefined) {
        res = await this.db
          .prepare(
            `SELECT * FROM memories
             WHERE scope = ?1 AND active = 1 AND owner_id IS NULL
             ORDER BY importance DESC, id ASC`
          )
          .bind(scope)
          .all<MemoryRow>();
      } else {
        res = await this.db
          .prepare(
            `SELECT * FROM memories
             WHERE scope = ?1 AND active = 1 AND owner_id = ?2
             ORDER BY importance DESC, id ASC`
          )
          .bind(scope, ownerId)
          .all<MemoryRow>();
      }

      return res.results.map(mapMemoryRow);
    } catch (err) {
      throw new DatabaseError(
        `Failed to list active memories for scope ${scope}, owner ${ownerId}`,
        err
      );
    }
  }

  async updateContent(
    id: number,
    data: UpdateMemoryInput
  ): Promise<Memory | null> {
    const existing = await this.getById(id);
    if (!existing) return null;

    const now = new Date().toISOString();
    const newContent = data.content !== undefined ? data.content : existing.content;
    const newImportance =
      data.importance !== undefined
        ? Math.max(0.0, Math.min(1.0, data.importance))
        : existing.importance;
    const newKey = data.memoryKey !== undefined ? data.memoryKey : existing.memoryKey;

    try {
      await this.db
        .prepare(
          `UPDATE memories
           SET content = ?1, importance = ?2, memory_key = ?3, updated_at = ?4
           WHERE id = ?5`
        )
        .bind(newContent, newImportance, newKey, now, id)
        .run();

      return await this.getById(id);
    } catch (err) {
      throw new DatabaseError(`Failed to update memory ${id}`, err);
    }
  }

  async softDelete(id: number): Promise<boolean> {
    const now = new Date().toISOString();
    try {
      const res = await this.db
        .prepare("UPDATE memories SET active = 0, updated_at = ?1 WHERE id = ?2 AND active = 1")
        .bind(now, id)
        .run();

      return (res.meta.changes ?? 0) > 0;
    } catch (err) {
      throw new DatabaseError(`Failed to soft_delete memory ${id}`, err);
    }
  }

  async softDeleteMany(ids: number[]): Promise<number> {
    if (!ids.length) return 0;
    const now = new Date().toISOString();
    const placeholders = ids.map((_, i) => `?${i + 2}`).join(", ");

    try {
      const res = await this.db
        .prepare(
          `UPDATE memories SET active = 0, updated_at = ?1
           WHERE id IN (${placeholders}) AND active = 1`
        )
        .bind(now, ...ids)
        .run();

      return res.meta.changes ?? 0;
    } catch (err) {
      throw new DatabaseError("Failed to soft_delete_many memories", err);
    }
  }

  async deleteAll(scope: MemoryScope, ownerId?: number | null): Promise<number> {
    try {
      const active = await this.listActive(scope, ownerId);
      const ids = active.map((m) => m.id);
      return await this.softDeleteMany(ids);
    } catch (err) {
      throw new DatabaseError(
        `Failed to delete_all memories for scope ${scope}, owner ${ownerId}`,
        err
      );
    }
  }

  async countActive(scope: MemoryScope, ownerId?: number | null): Promise<number> {
    try {
      let row: { cnt: number } | null = null;
      if (scope === "GLOBAL" || ownerId === null || ownerId === undefined) {
        row = await this.db
          .prepare(
            `SELECT count(id) as cnt FROM memories
             WHERE scope = ?1 AND active = 1 AND owner_id IS NULL`
          )
          .bind(scope)
          .first<{ cnt: number }>();
      } else {
        row = await this.db
          .prepare(
            `SELECT count(id) as cnt FROM memories
             WHERE scope = ?1 AND active = 1 AND owner_id = ?2`
          )
          .bind(scope, ownerId)
          .first<{ cnt: number }>();
      }

      return row?.cnt ?? 0;
    } catch (err) {
      throw new DatabaseError("Failed to count_active memories", err);
    }
  }

  async countAllByScope(): Promise<Record<string, number>> {
    try {
      const res = await this.db
        .prepare(
          "SELECT scope, count(id) as cnt FROM memories WHERE active = 1 GROUP BY scope"
        )
        .all<{ scope: string; cnt: number }>();

      const counts: Record<string, number> = {};
      for (const row of res.results) {
        counts[row.scope] = row.cnt;
      }
      return counts;
    } catch (err) {
      throw new DatabaseError("Failed to count_all_by_scope", err);
    }
  }

  async findByKeys(
    scope: MemoryScope,
    ownerId: number | null,
    keys: string[]
  ): Promise<Map<string, Memory>> {
    const map = new Map<string, Memory>();
    if (!keys.length) return map;

    try {
      let query: string;
      let res: D1Result<MemoryRow>;

      if (ownerId === null) {
        const placeholders = keys.map((_, i) => `?${i + 2}`).join(", ");
        query = `SELECT * FROM memories
                 WHERE scope = ?1 AND active = 1 AND owner_id IS NULL AND memory_key IN (${placeholders})`;
        res = await this.db.prepare(query).bind(scope, ...keys).all<MemoryRow>();
      } else {
        const placeholders = keys.map((_, i) => `?${i + 3}`).join(", ");
        query = `SELECT * FROM memories
                 WHERE scope = ?1 AND owner_id = ?2 AND active = 1 AND memory_key IN (${placeholders})`;
        res = await this.db.prepare(query).bind(scope, ownerId, ...keys).all<MemoryRow>();
      }

      for (const row of res.results) {
        if (row.memory_key) {
          map.set(row.memory_key, mapMemoryRow(row));
        }
      }
      return map;
    } catch (err) {
      throw new DatabaseError("Failed to find memories by keys", err);
    }
  }

  async allActiveForOwnerScopes(
    telegramUserId: number,
    chatId: number | null
  ): Promise<Memory[]> {
    try {
      let res: D1Result<MemoryRow>;
      if (chatId !== null && chatId !== undefined) {
        res = await this.db
          .prepare(
            `SELECT * FROM memories
             WHERE active = 1
               AND (
                 (scope = 'USER' AND owner_id = ?1)
                 OR (scope = 'GLOBAL' AND owner_id IS NULL)
                 OR (scope = 'GROUP' AND owner_id = ?2)
               )
             ORDER BY importance DESC, created_at DESC`
          )
          .bind(telegramUserId, chatId)
          .all<MemoryRow>();
      } else {
        res = await this.db
          .prepare(
            `SELECT * FROM memories
             WHERE active = 1
               AND (
                 (scope = 'USER' AND owner_id = ?1)
                 OR (scope = 'GLOBAL' AND owner_id IS NULL)
               )
             ORDER BY importance DESC, created_at DESC`
          )
          .bind(telegramUserId)
          .all<MemoryRow>();
      }

      return res.results.map(mapMemoryRow);
    } catch (err) {
      throw new DatabaseError(
        `Failed to get all active memories for user ${telegramUserId} / chat ${chatId}`,
        err
      );
    }
  }

  async softDeleteOwned(
    telegramUserId: number,
    memoryId: number
  ): Promise<boolean> {
    const now = new Date().toISOString();
    try {
      const res = await this.db
        .prepare(
          `UPDATE memories
           SET active = 0, updated_at = ?1
           WHERE id = ?2 AND scope = 'USER' AND owner_id = ?3 AND active = 1`
        )
        .bind(now, memoryId, telegramUserId)
        .run();

      return (res.meta.changes ?? 0) > 0;
    } catch (err) {
      throw new DatabaseError(
        `Failed to soft_delete_owned memory ${memoryId} for user ${telegramUserId}`,
        err
      );
    }
  }

  async evictLowestImportanceAuto(
    telegramUserId: number
  ): Promise<Memory | null> {
    try {
      const candidate = await this.db
        .prepare(
          `SELECT * FROM memories
           WHERE scope = 'USER' AND owner_id = ?1 AND active = 1 AND source = 'auto'
           ORDER BY importance ASC, id ASC
           LIMIT 1`
        )
        .bind(telegramUserId)
        .first<MemoryRow>();

      if (!candidate) return null;

      await this.softDelete(candidate.id);
      return mapMemoryRow(candidate);
    } catch (err) {
      throw new DatabaseError(
        `Failed to evict lowest importance auto memory for user ${telegramUserId}`,
        err
      );
    }
  }
}
