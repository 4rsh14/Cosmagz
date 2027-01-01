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

test("Cloudflare Infrastructure & D1 Validation", async (t) => {
  const persistPath = "/tmp/opencode/wrangler-test-state";
  fs.mkdirSync(persistPath, { recursive: true });

  // Bundle TypeScript entrypoint with esbuild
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
    d1Databases: { DB: "cosmagz-db-test" },
    kvNamespaces: { KV: "cosmagz-kv-test" },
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

  t.after(async () => {
    await mf.dispose();
  });

  await t.test("D1: migration applies and expected tables exist", async () => {
    const db = await mf.getD1Database("DB");
    assert.ok(db, "D1 binding exists");

    // Execute migration statements
    const statements = migrationSql
      .split(";")
      .map((s) => s.trim())
      .filter((s) => s.length > 0);

    for (const stmt of statements) {
      await db.prepare(stmt).run();
    }

    // Verify all 7 core tables exist
    const expectedTables = [
      "users",
      "groups",
      "messages",
      "memories",
      "usage_records",
      "admin_actions",
      "request_logs",
    ];

    const tablesRes = await db
      .prepare("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
      .all();

    const actualTableNames = tablesRes.results.map((r) => r.name);

    for (const table of expectedTables) {
      assert.ok(
        actualTableNames.includes(table),
        `Table '${table}' must exist in D1`
      );
    }
  });

  await t.test("D1: basic read/write and atomic quota pattern", async () => {
    const db = await mf.getD1Database("DB");

    // Clean any prior test user
    await db.prepare("DELETE FROM users WHERE telegram_user_id = ?").bind(999999).run();

    // Insert user
    await db
      .prepare(
        `INSERT INTO users (telegram_user_id, username, first_name, created_at, last_seen_at)
         VALUES (?1, ?2, ?3, ?4, ?5)`
      )
      .bind(
        999999,
        "test_user",
        "Test",
        new Date().toISOString(),
        new Date().toISOString()
      )
      .run();

    const user = await db
      .prepare("SELECT * FROM users WHERE telegram_user_id = ?")
      .bind(999999)
      .first();

    assert.ok(user, "User record must be retrievable");
    assert.equal(user.username, "test_user");
    assert.equal(user.subscription_tier, "FREE");

    // Atomic quota reserve simulation (try_consume pattern)
    const ensureSql = `INSERT INTO usage_records (user_id, period_type, period_key, requests, tokens_in, tokens_out, total_tokens)
                       VALUES (?1, ?2, ?3, 0, 0, 0, 0)
                       ON CONFLICT (user_id, period_type, period_key) DO NOTHING`;

    await db.prepare(ensureSql).bind(user.id, "daily", "2026-09-13").run();

    // Consume 1 within limit of 10
    const consumeSql = `UPDATE usage_records SET requests = requests + 1
                        WHERE user_id = ?1 AND period_type = ?2 AND period_key = ?3
                          AND (?4 IS NULL OR requests < ?4)`;

    const updateRes = await db
      .prepare(consumeSql)
      .bind(user.id, "daily", "2026-09-13", 10)
      .run();

    assert.equal(updateRes.meta.changes, 1, "Conditional update should succeed");

    const record = await db
      .prepare(
        "SELECT requests FROM usage_records WHERE user_id = ?1 AND period_type = ?2 AND period_key = ?3"
      )
      .bind(user.id, "daily", "2026-09-13")
      .first();

    assert.equal(record.requests, 1);
  });

  await t.test("KV: binding is accessible and supports put/get", async () => {
    const kv = await mf.getKVNamespace("KV");
    assert.ok(kv, "KV namespace exists");

    await kv.put("test_key", JSON.stringify({ tier: "PRO", maxTokens: 8000 }));
    const raw = await kv.get("test_key");
    assert.ok(raw);
    const parsed = JSON.parse(raw);
    assert.equal(parsed.tier, "PRO");
  });

  await t.test("Durable Object: ChatDO state, ring buffer and rate limiter", async () => {
    const ns = await mf.getDurableObjectNamespace("CHAT_DO");
    assert.ok(ns, "ChatDO namespace exists");

    const id = ns.idFromName("test-chat-123");
    const stub = ns.get(id);

    // Rate limiter check
    const rl1 = await stub.checkRateLimit(5, 60000);
    assert.equal(rl1.allowed, true);
    assert.equal(rl1.remaining, 4);

    // Record messages
    await stub.recordMessage({
      telegramMessageId: 101,
      role: "user",
      senderId: 999999,
      displayName: "Test User",
      text: "Hello Cosmagz!",
      sentAt: new Date().toISOString(),
    });

    await stub.recordMessage({
      telegramMessageId: 102,
      role: "assistant",
      text: "Hello! How can I help?",
      sentAt: new Date().toISOString(),
    });

    const recent = await stub.getRecentMessages(10);
    assert.equal(recent.length, 2);
    assert.equal(recent[0].telegramMessageId, 101);
    assert.equal(recent[0].text, "Hello Cosmagz!");
    assert.equal(recent[1].telegramMessageId, 102);
  });

  await t.test("Worker: /health and / endpoints return expected status", async () => {
    const resHealth = await mf.dispatchFetch("http://localhost/health");
    assert.equal(resHealth.status, 200);
    const dataHealth = await resHealth.json();
    assert.equal(dataHealth.status, "ok");
    assert.equal(dataHealth.checks.database, true);
    assert.equal(dataHealth.checks.kv, true);
    assert.equal(dataHealth.checks.durable_object, true);

    const resRoot = await mf.dispatchFetch("http://localhost/");
    assert.equal(resRoot.status, 200);
    const dataRoot = await resRoot.json();
    assert.equal(dataRoot.service, "cosmagz");
    assert.equal(dataRoot.stage, 3);
  });
});
