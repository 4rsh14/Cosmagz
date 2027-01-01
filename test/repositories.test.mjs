import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";
import miniflare from "miniflare";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const projectRoot = path.resolve(__dirname, "..");

test("Stage 3 — Native D1 Repositories Test Suite", async (t) => {
  const persistPath = "/tmp/opencode/wrangler-repo-test-state";
  fs.mkdirSync(persistPath, { recursive: true });

  // Compile database bundle for Node test runner in safe temp dir
  const compiledDbPath = "/tmp/opencode/compiled_db.mjs";
  await esbuild.build({
    entryPoints: [path.join(projectRoot, "src", "db", "index.ts")],
    bundle: true,
    format: "esm",
    outfile: compiledDbPath,
    target: "es2022",
    external: ["cloudflare:workers"],
  });
  const { createRepositories, CloudflareVectorStore } = await import(`file://${compiledDbPath}?t=${Date.now()}`);

  const buildResult = await esbuild.build({
    entryPoints: [path.join(projectRoot, "src", "index.ts")],
    bundle: true,
    format: "esm",
    write: false,
    target: "es2022",
    external: ["cloudflare:workers"],
  });
  const bundledScript = buildResult.outputFiles[0].text;

  const migrationSql = fs.readFileSync(
    path.join(projectRoot, "migrations", "0001_initial_schema.sql"),
    "utf-8"
  );

  const mfOpts = miniflare.convertV4MiniflareOptions({
    modules: true,
    script: bundledScript,
    compatibilityDate: "2025-02-15",
    resourcePersistencePath: persistPath,
    d1Databases: { DB: "cosmagz-repo-test-db" },
    kvNamespaces: { KV: "cosmagz-repo-test-kv" },
    durableObjects: {
      CHAT_DO: {
        className: "ChatDO",
        useSQLite: true,
      },
    },
    bindings: {
      ENVIRONMENT: "test",
      BOT_NAME_EN: "cosmagz",
      BOT_NAME_FA: "کسمگز",
    },
  });

  const mf = new miniflare.Miniflare(mfOpts);
  const db = await mf.getD1Database("DB");

  // Run schema migration
  const statements = migrationSql
    .split(";")
    .map((s) => s.trim())
    .filter((s) => s.length > 0);

  for (const stmt of statements) {
    await db.prepare(stmt).run();
  }

  // Ensure fresh tables for idempotent test runs
  await db.prepare("DELETE FROM users").run();
  await db.prepare("DELETE FROM groups").run();
  await db.prepare("DELETE FROM messages").run();
  await db.prepare("DELETE FROM memories").run();
  await db.prepare("DELETE FROM usage_records").run();
  await db.prepare("DELETE FROM admin_actions").run();
  await db.prepare("DELETE FROM request_logs").run();

  const repos = createRepositories(db);

  t.after(async () => {
    await mf.dispose();
    try {
      fs.unlinkSync(compiledDbPath);
    } catch {}
  });

  // -------------------------------------------------------------------------
  // 1. Users Repository
  // -------------------------------------------------------------------------
  await t.test("UserRepository: CRUD, uniqueness, and aggregates", async () => {
    // 1.1 Create user
    const created = await repos.users.create({
      telegramUserId: 111001,
      username: "alice",
      firstName: "Alice",
      lastName: "Smith",
      subscriptionTier: "FREE",
      status: "ACTIVE",
      settings: { lang: "fa", notifications: true },
    });

    assert.equal(created.telegramUserId, 111001);
    assert.equal(created.username, "alice");
    assert.equal(created.subscriptionTier, "FREE");
    assert.equal(created.settings.lang, "fa");

    // 1.2 Lookup by ID and Telegram ID
    const byId = await repos.users.getById(created.id);
    assert.ok(byId);
    assert.equal(byId.telegramUserId, 111001);

    const byTgId = await repos.users.getByTelegramId(111001);
    assert.ok(byTgId);
    assert.equal(byTgId.id, created.id);

    // 1.3 Uniqueness constraint
    await assert.rejects(
      async () => {
        await repos.users.create({ telegramUserId: 111001 });
      },
      (err) => err.name === "ConstraintViolationError"
    );

    // 1.4 getOrCreate: existing user with profile updates
    const { user: updated, created: wasCreated } = await repos.users.getOrCreate(
      111001,
      { username: "alice_updated", firstName: "Alice New" }
    );
    assert.equal(wasCreated, false);
    assert.equal(updated.username, "alice_updated");
    assert.equal(updated.firstName, "Alice New");

    // 1.5 getOrCreate: new user
    const { user: newUser, created: isNew } = await repos.users.getOrCreate(111002, {
      username: "bob",
      firstName: "Bob",
    });
    assert.equal(isNew, true);
    assert.equal(newUser.telegramUserId, 111002);

    // 1.6 Mutations: touchLastSeen, setTier, setSubscription, setStatus
    await repos.users.touchLastSeen(created.id, "2026-09-13T10:00:00.000Z");
    const touched = await repos.users.getById(created.id);
    assert.equal(touched?.lastSeenAt, "2026-09-13T10:00:00.000Z");

    await repos.users.setTier(created.id, "PRO");
    const proUser = await repos.users.getById(created.id);
    assert.equal(proUser?.subscriptionTier, "PRO");

    await repos.users.setSubscription(
      created.id,
      "PLUS",
      "2026-12-31T23:59:59.000Z"
    );
    const plusUser = await repos.users.getById(created.id);
    assert.equal(plusUser?.subscriptionTier, "PLUS");
    assert.equal(plusUser?.subscriptionExpiresAt, "2026-12-31T23:59:59.000Z");

    await repos.users.setStatus(created.id, "BANNED");
    const bannedUser = await repos.users.getById(created.id);
    assert.equal(bannedUser?.status, "BANNED");

    // 1.7 Counting methods
    const totalCount = await repos.users.countAll();
    assert.ok(totalCount >= 2);

    const activeRecent = await repos.users.countActiveSince("2026-09-13T00:00:00.000Z");
    assert.ok(activeRecent >= 1);

    const tierCounts = await repos.users.countByTier();
    assert.ok(tierCounts["PLUS"] >= 1);

    // 1.8 Non-existent user lookups return null
    assert.equal(await repos.users.getById(999999), null);
    assert.equal(await repos.users.getByTelegramId(999999999), null);
    assert.ok(tierCounts["FREE"] >= 1);
  });

  // -------------------------------------------------------------------------
  // 2. Groups Repository
  // -------------------------------------------------------------------------
  await t.test("GroupRepository: CRUD, upsert, and settings", async () => {
    // 2.1 Upsert: create new group
    const { group: group1, created: isNewGroup } = await repos.groups.upsert(
      -100222001,
      { title: "Dev Group", type: "supergroup" }
    );
    assert.equal(isNewGroup, true);
    assert.equal(group1.telegramChatId, -100222001);
    assert.equal(group1.title, "Dev Group");
    assert.equal(group1.type, "supergroup");
    assert.equal(group1.botEnabled, true);

    // 2.2 Lookup by chat ID and ID
    const byChatId = await repos.groups.getByChatId(-100222001);
    assert.ok(byChatId);
    assert.equal(byChatId.id, group1.id);

    const byId = await repos.groups.getById(group1.id);
    assert.ok(byId);
    assert.equal(byId.title, "Dev Group");

    // 2.3 Upsert: existing group updates title
    const { group: updatedGroup, created: wasCreated } = await repos.groups.upsert(
      -100222001,
      { title: "Dev Group Renamed" }
    );
    assert.equal(wasCreated, false);
    assert.equal(updatedGroup.title, "Dev Group Renamed");

    // 2.4 Mutations: setEnabled, setContextLimit, updateSettings
    await repos.groups.setEnabled(group1.id, false);
    const disabled = await repos.groups.getById(group1.id);
    assert.equal(disabled?.botEnabled, false);

    await repos.groups.setContextLimit(group1.id, 80);
    const limited = await repos.groups.getById(group1.id);
    assert.equal(limited?.contextLimit, 80);

    await repos.groups.updateSettings(group1.id, {
      personality: "friendly",
      lang: "fa",
    });
    const withSettings = await repos.groups.getById(group1.id);
    assert.equal(withSettings?.settings.personality, "friendly");

    const totalGroups = await repos.groups.countAll();
    assert.ok(totalGroups >= 1);

    // 2.6 Non-existent group lookups return null
    assert.equal(await repos.groups.getById(999999), null);
    assert.equal(await repos.groups.getByChatId(-999999999), null);
  });

  // -------------------------------------------------------------------------
  // 3. Messages Repository
  // -------------------------------------------------------------------------
  await t.test("MessageRepository: Add, deduplication, chronological history, reply chains & pruning", async () => {
    const chatId = -100333001;

    // 3.1 Insert messages
    const msg1 = await repos.messages.add({
      chatId,
      telegramMessageId: 1001,
      telegramUserId: 111001,
      username: "alice",
      displayName: "Alice",
      text: "First message in group",
      messageType: "text",
    });
    assert.ok(msg1);
    assert.equal(msg1.telegramMessageId, 1001);
    assert.equal(msg1.text, "First message in group");

    const msg2 = await repos.messages.add({
      chatId,
      telegramMessageId: 1002,
      telegramUserId: 111002,
      displayName: "Bob",
      text: "Reply to first message",
      replyToMessageId: 1001,
      messageType: "text",
    });
    assert.ok(msg2);

    const msg3 = await repos.messages.add({
      chatId,
      telegramMessageId: 1003,
      displayName: "Cosmagz",
      text: "Bot reply",
      replyToMessageId: 1002,
      messageType: "bot",
    });
    assert.ok(msg3);

    // 3.2 Deduplication: duplicate (chat_id, telegram_message_id) returns null
    const duplicate = await repos.messages.add({
      chatId,
      telegramMessageId: 1001,
      text: "Duplicate attempt",
    });
    assert.equal(duplicate, null);

    // 3.3 getRecent: chronological order (oldest -> newest)
    const recent = await repos.messages.getRecent(chatId, 10);
    assert.equal(recent.length, 3);
    assert.equal(recent[0].telegramMessageId, 1001);
    assert.equal(recent[1].telegramMessageId, 1002);
    assert.equal(recent[2].telegramMessageId, 1003);

    // 3.4 getByTelegramIds: map lookup for reply chain resolution
    const idMap = await repos.messages.getByTelegramIds(chatId, [1001, 1002, 9999]);
    assert.equal(idMap.size, 2);
    assert.equal(idMap.get(1001)?.text, "First message in group");
    assert.equal(idMap.get(1002)?.text, "Reply to first message");
    assert.equal(idMap.has(9999), false);

    // 3.5 getRecentByUser: user-specific recent window
    const aliceMsgs = await repos.messages.getRecentByUser(chatId, 111001, 5);
    assert.equal(aliceMsgs.length, 1);
    assert.equal(aliceMsgs[0].telegramMessageId, 1001);

    // 3.6 Prune keep latest
    // Add 2 more messages to exceed keep limit 2
    await repos.messages.add({
      chatId,
      telegramMessageId: 1004,
      text: "Message 4",
    });
    await repos.messages.add({
      chatId,
      telegramMessageId: 1005,
      text: "Message 5",
    });

    const pruned = await repos.messages.pruneKeepLatest(chatId, 2);
    assert.equal(pruned, 3); // 5 - 2 = 3 removed

    const afterPrune = await repos.messages.getRecent(chatId, 10);
    assert.equal(afterPrune.length, 2);
    assert.equal(afterPrune[0].telegramMessageId, 1004);
    assert.equal(afterPrune[1].telegramMessageId, 1005);

    // 3.7 Empty array handling
    const emptyMap = await repos.messages.getByTelegramIds(chatId, []);
    assert.equal(emptyMap.size, 0);

    // 3.8 countAll & topActiveGroups
    const msgCount = await repos.messages.countAll();
    assert.ok(msgCount >= 2);

    const topGroups = await repos.messages.topActiveGroups(5);
    assert.ok(topGroups.length >= 1);
    assert.equal(topGroups[0].chatId, chatId);

    // 3.9 pruneAllChats
    const globalPruned = await repos.messages.pruneAllChats(1);
    assert.equal(globalPruned, 1); // 2 - 1 = 1 removed
    const remaining = await repos.messages.getRecent(chatId, 10);
    assert.equal(remaining.length, 1);
  });

  // -------------------------------------------------------------------------
  // 4. Usage & Quota Repository
  // -------------------------------------------------------------------------
  await t.test("UsageRepository: Atomic conditional tryConsume, refund, tokens, reset & totals", async () => {
    const usageUser = await repos.users.getOrCreate(111999, { username: "usage_test" });
    const userId = usageUser.user.id;
    const periodType = "burst";
    const periodKey = "5h:12345";

    // 4.1 tryConsume within limit
    const consumed1 = await repos.usage.tryConsume(userId, periodType, periodKey, 2);
    assert.equal(consumed1, true);

    const consumed2 = await repos.usage.tryConsume(userId, periodType, periodKey, 2);
    assert.equal(consumed2, true);

    // Limit is 2; 3rd consumption must fail atomically
    const consumed3 = await repos.usage.tryConsume(userId, periodType, periodKey, 2);
    assert.equal(consumed3, false);

    let usage = await repos.usage.getUsage(userId, periodType, periodKey);
    assert.equal(usage?.requests, 2);

    // 4.2 Refund: decrements count, allowing subsequent tryConsume
    await repos.usage.refund(userId, periodType, periodKey, 1);
    usage = await repos.usage.getUsage(userId, periodType, periodKey);
    assert.equal(usage?.requests, 1);

    const consumedAfterRefund = await repos.usage.tryConsume(userId, periodType, periodKey, 2);
    assert.equal(consumedAfterRefund, true);

    // Refund clamp test: refunding 10 when requests is 2 should clamp at 0
    await repos.usage.refund(userId, periodType, periodKey, 10);
    usage = await repos.usage.getUsage(userId, periodType, periodKey);
    assert.equal(usage?.requests, 0);

    // 4.3 addTokens
    await repos.usage.addTokens(userId, periodType, periodKey, 150, 50);
    usage = await repos.usage.getUsage(userId, periodType, periodKey);
    assert.equal(usage?.tokensIn, 150);
    assert.equal(usage?.tokensOut, 50);
    assert.equal(usage?.totalTokens, 200);

    // 4.4 tryConsume with null limit (unlimited tier)
    const unlimitedOk = await repos.usage.tryConsume(userId, "monthly", "2026-09", null);
    assert.equal(unlimitedOk, true);

    // 4.5 Totals and topUsersByRequests
    const totals = await repos.usage.totals();
    assert.ok(totals.totalTokens >= 200);

    const top = await repos.usage.topUsersByRequests(5);
    assert.ok(top.length >= 1);
    assert.equal(top[0].userId, userId);

    // 4.6 resetAllForUser
    const resetOk = await repos.usage.resetAllForUser(userId);
    assert.equal(resetOk, true);

    usage = await repos.usage.getUsage(userId, periodType, periodKey);
    assert.equal(usage?.requests, 0);
    assert.equal(usage?.totalTokens, 0);

    // 4.7 Edge cases: non-positive limit, refund with amount <= 0, addTokenRow alias
    assert.equal(await repos.usage.tryConsume(userId, periodType, periodKey, 0), false);
    assert.equal(await repos.usage.tryConsume(userId, periodType, periodKey, -5), false);
    await repos.usage.refund(userId, periodType, periodKey, 0);
    await repos.usage.refund(userId, periodType, periodKey, -1);
    await repos.usage.addTokenRow(userId, periodType, periodKey, 10, 20);
    usage = await repos.usage.getUsage(userId, periodType, periodKey);
    assert.equal(usage?.totalTokens, 30);

    // 4.8 Concurrent tryConsume via Promise.all (5 concurrent requests for limit 3)
    const concurrentKey = "concurrent:test";
    const results = await Promise.all([
      repos.usage.tryConsume(userId, "minute", concurrentKey, 3),
      repos.usage.tryConsume(userId, "minute", concurrentKey, 3),
      repos.usage.tryConsume(userId, "minute", concurrentKey, 3),
      repos.usage.tryConsume(userId, "minute", concurrentKey, 3),
      repos.usage.tryConsume(userId, "minute", concurrentKey, 3),
    ]);
    const succeeded = results.filter((r) => r === true).length;
    const failed = results.filter((r) => r === false).length;
    assert.equal(succeeded, 3, "Exactly 3 concurrent requests must succeed");
    assert.equal(failed, 2, "Exactly 2 concurrent requests must fail");

    // 4.9 topUsersByRequests with monthlyKey filter
    const topMonthly = await repos.usage.topUsersByRequests(5, "2026-09");
    assert.ok(Array.isArray(topMonthly));
  });

  // -------------------------------------------------------------------------
  // 5. Memories Repository
  // -------------------------------------------------------------------------
  await t.test("MemoryRepository: Scopes, updates, soft delete, multi-owner search & auto eviction", async () => {
    const userTgId = 111001;
    const groupChatId = -100222001;

    // 5.1 Create memories across scopes
    const userMem = await repos.memories.create({
      scope: "USER",
      ownerId: userTgId,
      content: "User prefers concise answers",
      importance: 0.9,
      source: "user",
      memoryKey: "pref_concise",
    });
    assert.ok(userMem);
    assert.equal(userMem.memoryKey, "pref_concise");
    assert.equal(userMem.importance, 0.9);

    const groupMem = await repos.memories.create({
      scope: "GROUP",
      ownerId: groupChatId,
      content: "Group rule: no advertising",
      importance: 0.8,
      source: "admin",
    });
    assert.ok(groupMem);

    const globalMem = await repos.memories.create({
      scope: "GLOBAL",
      ownerId: null,
      content: "Developer is Arshia",
      importance: 1.0,
      source: "system",
    });
    assert.ok(globalMem);

    const autoMem = await repos.memories.create({
      scope: "USER",
      ownerId: userTgId,
      content: "Auto extracted low fact",
      importance: 0.2,
      source: "auto",
    });
    assert.ok(autoMem);

    // 5.2 listActive per scope
    const userActive = await repos.memories.listActive("USER", userTgId);
    assert.equal(userActive.length, 2);

    const globalActive = await repos.memories.listActive("GLOBAL");
    assert.ok(globalActive.length >= 1);

    // 5.3 allActiveForOwnerScopes: retrieves USER + GROUP + GLOBAL in a single query
    const collected = await repos.memories.allActiveForOwnerScopes(userTgId, groupChatId);
    assert.ok(collected.length >= 4);
    assert.equal(collected[0].importance >= collected[1].importance, true); // Sorted by importance desc

    // 5.4 findByKeys
    const keyMap = await repos.memories.findByKeys("USER", userTgId, ["pref_concise", "non_existent"]);
    assert.equal(keyMap.size, 1);
    assert.equal(keyMap.get("pref_concise")?.id, userMem.id);

    // 5.5 updateContent
    const updatedMem = await repos.memories.updateContent(userMem.id, {
      content: "User prefers extremely concise answers",
      importance: 0.95,
    });
    assert.equal(updatedMem?.content, "User prefers extremely concise answers");
    assert.equal(updatedMem?.importance, 0.95);

    // 5.6 softDeleteOwned: checks ownership
    const nonOwnerDelete = await repos.memories.softDeleteOwned(999999, userMem.id);
    assert.equal(nonOwnerDelete, false); // Blocked

    const ownerDelete = await repos.memories.softDeleteOwned(userTgId, userMem.id);
    assert.equal(ownerDelete, true);

    const checkSoftDeleted = await repos.memories.getById(userMem.id);
    assert.equal(checkSoftDeleted?.active, false);

    // 5.7 evictLowestImportanceAuto
    const evicted = await repos.memories.evictLowestImportanceAuto(userTgId);
    assert.ok(evicted);
    assert.equal(evicted.id, autoMem.id);
    assert.equal(evicted.importance, 0.2);

    // 5.8 deleteAll and countAllByScope
    const scopeCounts = await repos.memories.countAllByScope();
    assert.ok(scopeCounts["GROUP"] >= 1);
    assert.ok(scopeCounts["GLOBAL"] >= 1);

    const deletedGroupMems = await repos.memories.deleteAll("GROUP", groupChatId);
    assert.equal(deletedGroupMems, 1);

    // 5.9 Edge cases: countActive, global ownerId sanitization, findByKeys with ownerId=null
    const activeCount = await repos.memories.countActive("GLOBAL");
    assert.ok(activeCount >= 1);

    const sanitizedGlobal = await repos.memories.create({
      scope: "GLOBAL",
      ownerId: 999999, // Should be forced to null
      content: "Global instruction rule",
      memoryKey: "global_rule_test",
      importance: 0.8,
    });
    assert.equal(sanitizedGlobal.ownerId, null);

    const globalKeyMap = await repos.memories.findByKeys("GLOBAL", null, ["global_rule_test"]);
    assert.equal(globalKeyMap.size, 1);
    assert.equal(globalKeyMap.get("global_rule_test")?.id, sanitizedGlobal.id);

    // Eviction returns null when no auto memories exist
    const noEvict = await repos.memories.evictLowestImportanceAuto(99999999);
    assert.equal(noEvict, null);
  });

  // -------------------------------------------------------------------------
  // 6. Audit Repository
  // -------------------------------------------------------------------------
  await t.test("AuditRepository: Append-only logging and recent log queries", async () => {
    const action = await repos.audit.record({
      adminTelegramId: 123456789,
      action: "set_plan",
      targetUserId: 111001,
      previousValue: "FREE",
      newValue: "PLUS",
      details: { reason: "admin manual grant", duration: "30d" },
    });

    assert.ok(action);
    assert.equal(action.action, "set_plan");
    assert.equal(action.details?.reason, "admin manual grant");

    const recent = await repos.audit.listRecent(10);
    assert.ok(recent.length >= 1);
    assert.equal(recent[0].adminTelegramId, 123456789);
  });

  // -------------------------------------------------------------------------
  // 7. Request Logs Repository
  // -------------------------------------------------------------------------
  await t.test("RequestLogRepository: Telemetry logging and aggregate counts", async () => {
    await repos.requestLogs.record({
      requestId: "req-success-001",
      userTelegramId: 111001,
      chatId: -100222001,
      provider: "openrouter",
      model: "meta-llama/llama-3.3-70b-instruct",
      latencyMs: 1200,
      tokensIn: 850,
      tokensOut: 120,
      success: true,
    });

    await repos.requestLogs.record({
      requestId: "req-fail-002",
      userTelegramId: 111001,
      provider: "openrouter",
      model: "meta-llama/llama-3.3-70b-instruct",
      latencyMs: 5000,
      success: false,
      error: "Upstream rate limited (429)",
    });

    const counts = await repos.requestLogs.counts();
    assert.ok(counts.total >= 2);
    assert.ok(counts.successful >= 1);
    assert.ok(counts.failed >= 1);
  });

  // -------------------------------------------------------------------------
  // 8. Vectorize Abstraction
  // -------------------------------------------------------------------------
  await t.test("VectorStore: CloudflareVectorStore upsert, query and delete", async () => {
    const mockStorage = new Map();
    const mockIndex = {
      async upsert(vectors) {
        for (const v of vectors) {
          mockStorage.set(v.id, v);
        }
      },
      async query(vec, opts) {
        const matches = [];
        for (const [id, v] of mockStorage.entries()) {
          matches.push({ id, score: 0.95, values: v.values, metadata: v.metadata });
        }
        return { matches: matches.slice(0, opts.topK) };
      },
      async deleteByIds(ids) {
        for (const id of ids) {
          mockStorage.delete(id);
        }
      },
    };

    const vectorStore = new CloudflareVectorStore(mockIndex);
    await vectorStore.upsert([
      { id: "vec-1", values: [0.1, 0.2, 0.3], metadata: { memoryId: 10 } },
      { id: "vec-2", values: [0.4, 0.5, 0.6], metadata: { memoryId: 11 } },
    ]);

    const results = await vectorStore.query([0.1, 0.2, 0.3], 5);
    assert.equal(results.length, 2);
    assert.equal(results[0].id, "vec-1");
    assert.equal(results[0].score, 0.95);
    assert.equal(results[0].metadata?.memoryId, 10);

    await vectorStore.deleteByIds(["vec-1"]);
    const afterDelete = await vectorStore.query([0.1, 0.2, 0.3], 5);
    assert.equal(afterDelete.length, 1);
    assert.equal(afterDelete[0].id, "vec-2");
  });
});
