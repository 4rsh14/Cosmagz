import {
  CreateUserInput,
  SubscriptionTier,
  User,
  UserProfileInput,
  UserRow,
  UserStatus,
} from "../types";
import { ConstraintViolationError, DatabaseError } from "../errors";

export interface UserRepository {
  getById(id: number): Promise<User | null>;
  getByTelegramId(telegramUserId: number): Promise<User | null>;
  create(data: CreateUserInput): Promise<User>;
  getOrCreate(
    telegramUserId: number,
    profile?: UserProfileInput
  ): Promise<{ user: User; created: boolean }>;
  touchLastSeen(id: number, timestamp?: string): Promise<void>;
  setTier(id: number, tier: SubscriptionTier): Promise<void>;
  setSubscription(
    id: number,
    tier: SubscriptionTier,
    expiresAt: string | null
  ): Promise<void>;
  setStatus(id: number, status: UserStatus): Promise<void>;
  countAll(): Promise<number>;
  countActiveSince(since: string): Promise<number>;
  countByTier(): Promise<Record<string, number>>;
}

export function mapUserRow(row: UserRow): User {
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
    telegramUserId: row.telegram_user_id,
    username: row.username,
    firstName: row.first_name,
    lastName: row.last_name,
    createdAt: row.created_at,
    lastSeenAt: row.last_seen_at,
    subscriptionTier: (row.subscription_tier?.toUpperCase() as SubscriptionTier) || "FREE",
    subscriptionExpiresAt: row.subscription_expires_at,
    status: (row.status?.toUpperCase() as UserStatus) || "ACTIVE",
    settings: parsedSettings,
  };
}

export class D1UserRepository implements UserRepository {
  constructor(private readonly db: D1Database) {}

  async getById(id: number): Promise<User | null> {
    try {
      const row = await this.db
        .prepare("SELECT * FROM users WHERE id = ?1")
        .bind(id)
        .first<UserRow>();
      return row ? mapUserRow(row) : null;
    } catch (err) {
      throw new DatabaseError(`Failed to fetch user by id ${id}`, err);
    }
  }

  async getByTelegramId(telegramUserId: number): Promise<User | null> {
    try {
      const row = await this.db
        .prepare("SELECT * FROM users WHERE telegram_user_id = ?1")
        .bind(telegramUserId)
        .first<UserRow>();
      return row ? mapUserRow(row) : null;
    } catch (err) {
      throw new DatabaseError(
        `Failed to fetch user by telegram_user_id ${telegramUserId}`,
        err
      );
    }
  }

  async create(data: CreateUserInput): Promise<User> {
    const now = new Date().toISOString();
    const tier = data.subscriptionTier || "FREE";
    const status = data.status || "ACTIVE";
    const settingsStr = JSON.stringify(data.settings || {});

    try {
      const res = await this.db
        .prepare(
          `INSERT INTO users (
            telegram_user_id, username, first_name, last_name,
            created_at, last_seen_at, subscription_tier,
            subscription_expires_at, status, settings
          ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)`
        )
        .bind(
          data.telegramUserId,
          data.username ?? null,
          data.firstName ?? null,
          data.lastName ?? null,
          now,
          now,
          tier,
          data.subscriptionExpiresAt ?? null,
          status,
          settingsStr
        )
        .run();

      const newId = res.meta.last_row_id;
      const user = await this.getById(newId);
      if (!user) {
        throw new DatabaseError(`User created with id ${newId} but failed to re-fetch`);
      }
      return user;
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      if (message.includes("UNIQUE constraint failed")) {
        throw new ConstraintViolationError(
          `User with telegram_user_id ${data.telegramUserId} already exists`,
          err
        );
      }
      throw new DatabaseError(
        `Failed to create user ${data.telegramUserId}: ${message}`,
        err
      );
    }
  }

  async getOrCreate(
    telegramUserId: number,
    profile?: UserProfileInput
  ): Promise<{ user: User; created: boolean }> {
    const existing = await this.getByTelegramId(telegramUserId);
    if (existing) {
      // Check if profile details changed
      const newUsername = profile?.username !== undefined ? profile.username : existing.username;
      const newFirstName = profile?.firstName !== undefined ? profile.firstName : existing.firstName;
      const newLastName = profile?.lastName !== undefined ? profile.lastName : existing.lastName;

      if (
        newUsername !== existing.username ||
        newFirstName !== existing.firstName ||
        newLastName !== existing.lastName
      ) {
        await this.db
          .prepare(
            `UPDATE users SET username = ?1, first_name = ?2, last_name = ?3 WHERE id = ?4`
          )
          .bind(newUsername, newFirstName, newLastName, existing.id)
          .run();

        const updated = await this.getById(existing.id);
        return { user: updated || existing, created: false };
      }

      return { user: existing, created: false };
    }

    try {
      const created = await this.create({
        telegramUserId,
        username: profile?.username,
        firstName: profile?.firstName,
        lastName: profile?.lastName,
      });
      return { user: created, created: true };
    } catch (err) {
      if (err instanceof ConstraintViolationError) {
        // Handled race condition: another isolate created user concurrently
        const fallback = await this.getByTelegramId(telegramUserId);
        if (fallback) return { user: fallback, created: false };
      }
      throw err;
    }
  }

  async touchLastSeen(id: number, timestamp?: string): Promise<void> {
    const now = timestamp || new Date().toISOString();
    try {
      await this.db
        .prepare("UPDATE users SET last_seen_at = ?1 WHERE id = ?2")
        .bind(now, id)
        .run();
    } catch (err) {
      throw new DatabaseError(`Failed to touch_last_seen for user ${id}`, err);
    }
  }

  async setTier(id: number, tier: SubscriptionTier): Promise<void> {
    try {
      await this.db
        .prepare("UPDATE users SET subscription_tier = ?1 WHERE id = ?2")
        .bind(tier.toUpperCase(), id)
        .run();
    } catch (err) {
      throw new DatabaseError(`Failed to set_tier for user ${id}`, err);
    }
  }

  async setSubscription(
    id: number,
    tier: SubscriptionTier,
    expiresAt: string | null
  ): Promise<void> {
    try {
      await this.db
        .prepare(
          "UPDATE users SET subscription_tier = ?1, subscription_expires_at = ?2 WHERE id = ?3"
        )
        .bind(tier.toUpperCase(), expiresAt, id)
        .run();
    } catch (err) {
      throw new DatabaseError(`Failed to set_subscription for user ${id}`, err);
    }
  }

  async setStatus(id: number, status: UserStatus): Promise<void> {
    try {
      await this.db
        .prepare("UPDATE users SET status = ?1 WHERE id = ?2")
        .bind(status.toUpperCase(), id)
        .run();
    } catch (err) {
      throw new DatabaseError(`Failed to set_status for user ${id}`, err);
    }
  }

  async countAll(): Promise<number> {
    try {
      const row = await this.db
        .prepare("SELECT count(id) as cnt FROM users")
        .first<{ cnt: number }>();
      return row?.cnt ?? 0;
    } catch (err) {
      throw new DatabaseError("Failed to count_all users", err);
    }
  }

  async countActiveSince(since: string): Promise<number> {
    try {
      const row = await this.db
        .prepare("SELECT count(id) as cnt FROM users WHERE last_seen_at >= ?1")
        .bind(since)
        .first<{ cnt: number }>();
      return row?.cnt ?? 0;
    } catch (err) {
      throw new DatabaseError(`Failed to count_active_since ${since}`, err);
    }
  }

  async countByTier(): Promise<Record<string, number>> {
    try {
      const res = await this.db
        .prepare(
          "SELECT subscription_tier, count(id) as cnt FROM users GROUP BY subscription_tier"
        )
        .all<{ subscription_tier: string; cnt: number }>();

      const counts: Record<string, number> = {};
      for (const row of res.results) {
        counts[row.subscription_tier] = row.cnt;
      }
      return counts;
    } catch (err) {
      throw new DatabaseError("Failed to count_by_tier", err);
    }
  }
}
