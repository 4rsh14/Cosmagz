/**
 * Domain entity types, database row interfaces, and repository DTOs.
 * Matches D1 schema in migrations/0001_initial_schema.sql.
 */

export type SubscriptionTier = "FREE" | "PRO" | "PLUS" | "ULTRA";

export type UserStatus = "ACTIVE" | "BANNED" | "DISABLED";

export type MessageType = "text" | "command" | "bot" | "system" | "other";

export type MemoryScope = "USER" | "GROUP" | "GLOBAL";

export type MemorySource = "auto" | "user" | "admin" | "system";

// ---------------------------------------------------------------------------
// Raw D1 Table Row Interfaces (as returned by SQLite queries)
// ---------------------------------------------------------------------------

export interface UserRow {
  id: number;
  telegram_user_id: number;
  username: string | null;
  first_name: string | null;
  last_name: string | null;
  created_at: string;
  last_seen_at: string;
  subscription_tier: string;
  subscription_expires_at: string | null;
  status: string;
  settings: string;
}

export interface GroupRow {
  id: number;
  telegram_chat_id: number;
  title: string | null;
  type: string;
  created_at: string;
  updated_at: string;
  settings: string;
  context_limit: number | null;
  bot_enabled: number; // 0 or 1 in SQLite
}

export interface MessageRow {
  id: number;
  chat_id: number;
  telegram_message_id: number;
  telegram_user_id: number | null;
  username: string | null;
  display_name: string | null;
  text: string | null;
  sent_at: string;
  reply_to_message_id: number | null;
  message_type: string;
  meta: string;
}

export interface MemoryRow {
  id: number;
  scope: string;
  owner_id: number | null;
  content: string;
  memory_key: string | null;
  importance: number;
  source: string;
  active: number; // 0 or 1 in SQLite
  created_at: string;
  updated_at: string;
}

export interface UsageRecordRow {
  id: number;
  user_id: number;
  period_type: string;
  period_key: string;
  requests: number;
  tokens_in: number;
  tokens_out: number;
  total_tokens: number;
}

export interface AdminActionRow {
  id: number;
  admin_telegram_id: number;
  target_user_id: number | null;
  action: string;
  previous_value: string | null;
  new_value: string | null;
  details: string | null;
  created_at: string;
}

export interface RequestLogRow {
  id: number;
  request_id: string;
  user_telegram_id: number | null;
  chat_id: number | null;
  provider: string | null;
  model: string | null;
  latency_ms: number | null;
  tokens_in: number | null;
  tokens_out: number | null;
  success: number; // 0 or 1 in SQLite
  error: string | null;
  created_at: string;
}

// ---------------------------------------------------------------------------
// Domain Entity Interfaces (typed with parsed JSON & standard booleans)
// ---------------------------------------------------------------------------

export interface User {
  id: number;
  telegramUserId: number;
  username: string | null;
  firstName: string | null;
  lastName: string | null;
  createdAt: string;
  lastSeenAt: string;
  subscriptionTier: SubscriptionTier;
  subscriptionExpiresAt: string | null;
  status: UserStatus;
  settings: Record<string, unknown>;
}

export interface Group {
  id: number;
  telegramChatId: number;
  title: string | null;
  type: string;
  createdAt: string;
  updatedAt: string;
  settings: Record<string, unknown>;
  contextLimit: number | null;
  botEnabled: boolean;
}

export interface Message {
  id: number;
  chatId: number;
  telegramMessageId: number;
  telegramUserId: number | null;
  username: string | null;
  displayName: string | null;
  text: string | null;
  sentAt: string;
  replyToMessageId: number | null;
  messageType: MessageType;
  meta: Record<string, unknown>;
}

export interface Memory {
  id: number;
  scope: MemoryScope;
  ownerId: number | null;
  content: string;
  memoryKey: string | null;
  importance: number;
  source: MemorySource;
  active: boolean;
  createdAt: string;
  updatedAt: string;
}

export interface UsageRecord {
  id: number;
  userId: number;
  periodType: string;
  periodKey: string;
  requests: number;
  tokensIn: number;
  tokensOut: number;
  totalTokens: number;
}

export interface AdminAction {
  id: number;
  adminTelegramId: number;
  targetUserId: number | null;
  action: string;
  previousValue: string | null;
  newValue: string | null;
  details: Record<string, unknown> | null;
  createdAt: string;
}

export interface RequestLog {
  id: number;
  requestId: string;
  userTelegramId: number | null;
  chatId: number | null;
  provider: string | null;
  model: string | null;
  latencyMs: number | null;
  tokensIn: number | null;
  tokensOut: number | null;
  success: boolean;
  error: string | null;
  createdAt: string;
}

// ---------------------------------------------------------------------------
// Input DTOs
// ---------------------------------------------------------------------------

export interface CreateUserInput {
  telegramUserId: number;
  username?: string | null;
  firstName?: string | null;
  lastName?: string | null;
  subscriptionTier?: SubscriptionTier;
  subscriptionExpiresAt?: string | null;
  status?: UserStatus;
  settings?: Record<string, unknown>;
}

export interface UserProfileInput {
  username?: string | null;
  firstName?: string | null;
  lastName?: string | null;
}

export interface CreateGroupInput {
  telegramChatId: number;
  title?: string | null;
  type?: string;
  settings?: Record<string, unknown>;
  contextLimit?: number | null;
  botEnabled?: boolean;
}

export interface CreateMessageInput {
  chatId: number;
  telegramMessageId: number;
  telegramUserId?: number | null;
  username?: string | null;
  displayName?: string | null;
  text?: string | null;
  sentAt?: string;
  replyToMessageId?: number | null;
  messageType?: MessageType;
  meta?: Record<string, unknown>;
}

export interface CreateMemoryInput {
  scope: MemoryScope;
  ownerId?: number | null;
  content: string;
  importance?: number;
  source?: MemorySource;
  memoryKey?: string | null;
}

export interface UpdateMemoryInput {
  content?: string;
  importance?: number;
  memoryKey?: string | null;
}

export interface CreateAuditInput {
  adminTelegramId: number;
  action: string;
  targetUserId?: number | null;
  previousValue?: string | null;
  newValue?: string | null;
  details?: Record<string, unknown> | null;
}

export interface CreateRequestLogInput {
  requestId: string;
  userTelegramId?: number | null;
  chatId?: number | null;
  provider?: string | null;
  model?: string | null;
  latencyMs?: number | null;
  tokensIn?: number | null;
  tokensOut?: number | null;
  success?: boolean;
  error?: string | null;
}
