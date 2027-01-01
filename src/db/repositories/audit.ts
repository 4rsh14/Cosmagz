import { AdminAction, AdminActionRow, CreateAuditInput } from "../types";
import { DatabaseError } from "../errors";

export interface AuditRepository {
  record(data: CreateAuditInput): Promise<AdminAction>;
  listRecent(limit?: number): Promise<AdminAction[]>;
}

export function mapAdminActionRow(row: AdminActionRow): AdminAction {
  let parsedDetails: Record<string, unknown> | null = null;
  if (row.details) {
    try {
      parsedDetails = JSON.parse(row.details);
    } catch {
      parsedDetails = null;
    }
  }

  return {
    id: row.id,
    adminTelegramId: row.admin_telegram_id,
    targetUserId: row.target_user_id,
    action: row.action,
    previousValue: row.previous_value,
    newValue: row.new_value,
    details: parsedDetails,
    createdAt: row.created_at,
  };
}

export class D1AuditRepository implements AuditRepository {
  constructor(private readonly db: D1Database) {}

  async record(data: CreateAuditInput): Promise<AdminAction> {
    const now = new Date().toISOString();
    const detailsStr = data.details ? JSON.stringify(data.details) : null;

    try {
      const res = await this.db
        .prepare(
          `INSERT INTO admin_actions (
            admin_telegram_id, target_user_id, action, previous_value,
            new_value, details, created_at
          ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)`
        )
        .bind(
          data.adminTelegramId,
          data.targetUserId ?? null,
          data.action,
          data.previousValue ?? null,
          data.newValue ?? null,
          detailsStr,
          now
        )
        .run();

      const newId = res.meta.last_row_id;
      const row = await this.db
        .prepare("SELECT * FROM admin_actions WHERE id = ?1")
        .bind(newId)
        .first<AdminActionRow>();

      if (!row) {
        throw new DatabaseError(`Admin action recorded with id ${newId} but failed to re-fetch`);
      }
      return mapAdminActionRow(row);
    } catch (err) {
      throw new DatabaseError("Failed to record admin action", err);
    }
  }

  async listRecent(limit = 50): Promise<AdminAction[]> {
    try {
      const res = await this.db
        .prepare(
          "SELECT * FROM admin_actions ORDER BY id DESC LIMIT ?1"
        )
        .bind(limit)
        .all<AdminActionRow>();

      return res.results.map(mapAdminActionRow);
    } catch (err) {
      throw new DatabaseError("Failed to list recent admin actions", err);
    }
  }
}
