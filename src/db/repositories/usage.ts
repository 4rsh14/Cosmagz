import { UsageRecord, UsageRecordRow } from "../types";
import { DatabaseError } from "../errors";

export interface UsageRepository {
  ensureRow(userId: number, periodType: string, periodKey: string): Promise<void>;
  tryConsume(
    userId: number,
    periodType: string,
    periodKey: string,
    limit: number | null
  ): Promise<boolean>;
  refund(
    userId: number,
    periodType: string,
    periodKey: string,
    amount?: number
  ): Promise<void>;
  addTokens(
    userId: number,
    periodType: string,
    periodKey: string,
    tokensIn: number,
    tokensOut: number
  ): Promise<void>;
  addTokenRow(
    userId: number,
    periodType: string,
    periodKey: string,
    tokensIn: number,
    tokensOut: number
  ): Promise<void>;
  getUsage(
    userId: number,
    periodType: string,
    periodKey: string
  ): Promise<UsageRecord | null>;
  resetAllForUser(userId: number): Promise<boolean>;
  totals(): Promise<{
    requests: number;
    tokensIn: number;
    tokensOut: number;
    totalTokens: number;
  }>;
  topUsersByRequests(
    limit?: number,
    monthlyKey?: string
  ): Promise<Array<{ userId: number; requests: number }>>;
}

export function mapUsageRecordRow(row: UsageRecordRow): UsageRecord {
  return {
    id: row.id,
    userId: row.user_id,
    periodType: row.period_type,
    periodKey: row.period_key,
    requests: row.requests,
    tokensIn: row.tokens_in,
    tokensOut: row.tokens_out,
    totalTokens: row.total_tokens,
  };
}

export class D1UsageRepository implements UsageRepository {
  constructor(private readonly db: D1Database) {}

  async ensureRow(
    userId: number,
    periodType: string,
    periodKey: string
  ): Promise<void> {
    try {
      await this.db
        .prepare(
          `INSERT INTO usage_records (
            user_id, period_type, period_key, requests, tokens_in, tokens_out, total_tokens
          ) VALUES (?1, ?2, ?3, 0, 0, 0, 0)
          ON CONFLICT (user_id, period_type, period_key) DO NOTHING`
        )
        .bind(userId, periodType, periodKey)
        .run();
    } catch (err) {
      throw new DatabaseError(
        `Failed to ensure usage row for user ${userId}, period ${periodType}:${periodKey}`,
        err
      );
    }
  }

  async tryConsume(
    userId: number,
    periodType: string,
    periodKey: string,
    limit: number | null
  ): Promise<boolean> {
    if (limit !== null && limit <= 0) {
      return false;
    }

    try {
      // 1. Ensure row exists first
      await this.ensureRow(userId, periodType, periodKey);

      // 2. Perform atomic conditional update
      let res: D1Response;
      if (limit !== null) {
        res = await this.db
          .prepare(
            `UPDATE usage_records
             SET requests = requests + 1
             WHERE user_id = ?1 AND period_type = ?2 AND period_key = ?3
               AND (requests + 1) <= ?4`
          )
          .bind(userId, periodType, periodKey, limit)
          .run();
      } else {
        res = await this.db
          .prepare(
            `UPDATE usage_records
             SET requests = requests + 1
             WHERE user_id = ?1 AND period_type = ?2 AND period_key = ?3`
          )
          .bind(userId, periodType, periodKey)
          .run();
      }

      return (res.meta.changes ?? 0) === 1;
    } catch (err) {
      throw new DatabaseError(
        `Failed to try_consume quota for user ${userId}, period ${periodType}:${periodKey}`,
        err
      );
    }
  }

  async refund(
    userId: number,
    periodType: string,
    periodKey: string,
    amount = 1
  ): Promise<void> {
    if (amount <= 0) {
      return;
    }

    try {
      await this.ensureRow(userId, periodType, periodKey);

      await this.db
        .prepare(
          `UPDATE usage_records
           SET requests = CASE WHEN requests >= ?4 THEN requests - ?4 ELSE 0 END
           WHERE user_id = ?1 AND period_type = ?2 AND period_key = ?3`
        )
        .bind(userId, periodType, periodKey, amount)
        .run();
    } catch (err) {
      throw new DatabaseError(
        `Failed to refund quota for user ${userId}, period ${periodType}:${periodKey}`,
        err
      );
    }
  }

  async addTokens(
    userId: number,
    periodType: string,
    periodKey: string,
    tokensIn: number,
    tokensOut: number
  ): Promise<void> {
    try {
      await this.ensureRow(userId, periodType, periodKey);

      await this.db
        .prepare(
          `UPDATE usage_records
           SET tokens_in = tokens_in + ?4,
               tokens_out = tokens_out + ?5,
               total_tokens = total_tokens + (?4 + ?5)
           WHERE user_id = ?1 AND period_type = ?2 AND period_key = ?3`
        )
        .bind(userId, periodType, periodKey, tokensIn, tokensOut)
        .run();
    } catch (err) {
      throw new DatabaseError(
        `Failed to add tokens for user ${userId}, period ${periodType}:${periodKey}`,
        err
      );
    }
  }

  async addTokenRow(
    userId: number,
    periodType: string,
    periodKey: string,
    tokensIn: number,
    tokensOut: number
  ): Promise<void> {
    return this.addTokens(userId, periodType, periodKey, tokensIn, tokensOut);
  }

  async getUsage(
    userId: number,
    periodType: string,
    periodKey: string
  ): Promise<UsageRecord | null> {
    try {
      const row = await this.db
        .prepare(
          `SELECT * FROM usage_records
           WHERE user_id = ?1 AND period_type = ?2 AND period_key = ?3`
        )
        .bind(userId, periodType, periodKey)
        .first<UsageRecordRow>();

      return row ? mapUsageRecordRow(row) : null;
    } catch (err) {
      throw new DatabaseError(
        `Failed to get_usage for user ${userId}, period ${periodType}:${periodKey}`,
        err
      );
    }
  }

  async resetAllForUser(userId: number): Promise<boolean> {
    try {
      const res = await this.db
        .prepare(
          `UPDATE usage_records
           SET requests = 0, tokens_in = 0, tokens_out = 0, total_tokens = 0
           WHERE user_id = ?1`
        )
        .bind(userId)
        .run();

      return (res.meta.changes ?? 0) > 0;
    } catch (err) {
      throw new DatabaseError(
        `Failed to reset_all_for_user ${userId}`,
        err
      );
    }
  }

  async totals(): Promise<{
    requests: number;
    tokensIn: number;
    tokensOut: number;
    totalTokens: number;
  }> {
    try {
      const row = await this.db
        .prepare(
          `SELECT
             COALESCE(SUM(requests), 0) as req,
             COALESCE(SUM(tokens_in), 0) as tin,
             COALESCE(SUM(tokens_out), 0) as tout,
             COALESCE(SUM(total_tokens), 0) as total
           FROM usage_records`
        )
        .first<{ req: number; tin: number; tout: number; total: number }>();

      return {
        requests: row?.req ?? 0,
        tokensIn: row?.tin ?? 0,
        tokensOut: row?.tout ?? 0,
        totalTokens: row?.total ?? 0,
      };
    } catch (err) {
      throw new DatabaseError("Failed to calculate totals", err);
    }
  }

  async topUsersByRequests(
    limit = 10,
    monthlyKey?: string
  ): Promise<Array<{ userId: number; requests: number }>> {
    try {
      let query: string;
      let res: D1Result<{ user_id: number; req: number }>;

      if (monthlyKey) {
        query = `SELECT user_id, SUM(requests) as req
                 FROM usage_records
                 WHERE period_type = 'monthly' AND period_key = ?1
                 GROUP BY user_id
                 ORDER BY req DESC
                 LIMIT ?2`;
        res = await this.db.prepare(query).bind(monthlyKey, limit).all();
      } else {
        query = `SELECT user_id, SUM(requests) as req
                 FROM usage_records
                 GROUP BY user_id
                 ORDER BY req DESC
                 LIMIT ?1`;
        res = await this.db.prepare(query).bind(limit).all();
      }

      return res.results.map((r) => ({
        userId: r.user_id,
        requests: r.req,
      }));
    } catch (err) {
      throw new DatabaseError("Failed to fetch top_users_by_requests", err);
    }
  }
}
