export * from "./types";
export * from "./errors";
export * from "./vectorize";

export { D1UserRepository, mapUserRow } from "./repositories/users";
export type { UserRepository } from "./repositories/users";
export { D1GroupRepository, mapGroupRow } from "./repositories/groups";
export type { GroupRepository } from "./repositories/groups";
export { D1MessageRepository, mapMessageRow } from "./repositories/messages";
export type { MessageRepository } from "./repositories/messages";
export { D1UsageRepository, mapUsageRecordRow } from "./repositories/usage";
export type { UsageRepository } from "./repositories/usage";
export { D1MemoryRepository, mapMemoryRow } from "./repositories/memories";
export type { MemoryRepository } from "./repositories/memories";
export { D1AuditRepository, mapAdminActionRow } from "./repositories/audit";
export type { AuditRepository } from "./repositories/audit";
export { D1RequestLogRepository, mapRequestLogRow } from "./repositories/request_logs";
export type { RequestLogRepository } from "./repositories/request_logs";

import { D1UserRepository, UserRepository } from "./repositories/users";
import { D1GroupRepository, GroupRepository } from "./repositories/groups";
import { D1MessageRepository, MessageRepository } from "./repositories/messages";
import { D1UsageRepository, UsageRepository } from "./repositories/usage";
import { D1MemoryRepository, MemoryRepository } from "./repositories/memories";
import { D1AuditRepository, AuditRepository } from "./repositories/audit";
import { D1RequestLogRepository, RequestLogRepository } from "./repositories/request_logs";

export interface Repositories {
  users: UserRepository;
  groups: GroupRepository;
  messages: MessageRepository;
  usage: UsageRepository;
  memories: MemoryRepository;
  audit: AuditRepository;
  requestLogs: RequestLogRepository;
}

/**
 * Creates a complete repository bundle over Cloudflare D1.
 * Equivalent to Repositories(session) in the Python architecture.
 */
export function createRepositories(db: D1Database): Repositories {
  return {
    users: new D1UserRepository(db),
    groups: new D1GroupRepository(db),
    messages: new D1MessageRepository(db),
    usage: new D1UsageRepository(db),
    memories: new D1MemoryRepository(db),
    audit: new D1AuditRepository(db),
    requestLogs: new D1RequestLogRepository(db),
  };
}
