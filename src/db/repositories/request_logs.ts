import { CreateRequestLogInput, RequestLog, RequestLogRow } from "../types";
import { DatabaseError } from "../errors";

export interface RequestLogRepository {
  record(data: CreateRequestLogInput): Promise<RequestLog>;
  counts(): Promise<{ total: number; successful: number; failed: number }>;
}

export function mapRequestLogRow(row: RequestLogRow): RequestLog {
  return {
    id: row.id,
    requestId: row.request_id,
    userTelegramId: row.user_telegram_id,
    chatId: row.chat_id,
    provider: row.provider,
    model: row.model,
    latencyMs: row.latency_ms,
    tokensIn: row.tokens_in,
    tokensOut: row.tokens_out,
    success: Boolean(row.success),
    error: row.error,
    createdAt: row.created_at,
  };
}

export class D1RequestLogRepository implements RequestLogRepository {
  constructor(private readonly db: D1Database) {}

  async record(data: CreateRequestLogInput): Promise<RequestLog> {
    const now = new Date().toISOString();
    const success = data.success !== undefined ? (data.success ? 1 : 0) : 0;

    try {
      const res = await this.db
        .prepare(
          `INSERT INTO request_logs (
            request_id, user_telegram_id, chat_id, provider, model,
            latency_ms, tokens_in, tokens_out, success, error, created_at
          ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)`
        )
        .bind(
          data.requestId,
          data.userTelegramId ?? null,
          data.chatId ?? null,
          data.provider ?? null,
          data.model ?? null,
          data.latencyMs ?? null,
          data.tokensIn ?? null,
          data.tokensOut ?? null,
          success,
          data.error ?? null,
          now
        )
        .run();

      const newId = res.meta.last_row_id;
      const row = await this.db
        .prepare("SELECT * FROM request_logs WHERE id = ?1")
        .bind(newId)
        .first<RequestLogRow>();

      if (!row) {
        throw new DatabaseError(`Request log recorded with id ${newId} but failed to re-fetch`);
      }
      return mapRequestLogRow(row);
    } catch (err) {
      throw new DatabaseError("Failed to record request log", err);
    }
  }

  async counts(): Promise<{ total: number; successful: number; failed: number }> {
    try {
      const row = await this.db
        .prepare(
          `SELECT
             count(id) as total,
             coalesce(sum(CASE WHEN success = 1 THEN 1 ELSE 0 END), 0) as success_count,
             coalesce(sum(CASE WHEN success = 0 THEN 1 ELSE 0 END), 0) as fail_count
           FROM request_logs`
        )
        .first<{ total: number; success_count: number; fail_count: number }>();

      return {
        total: row?.total ?? 0,
        successful: row?.success_count ?? 0,
        failed: row?.fail_count ?? 0,
      };
    } catch (err) {
      throw new DatabaseError("Failed to fetch request log counts", err);
    }
  }
}
