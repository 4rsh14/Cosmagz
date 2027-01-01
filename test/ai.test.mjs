import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const projectRoot = path.resolve(__dirname, "..");

const compiledAiPath = "/tmp/opencode/compiled_ai.mjs";
await esbuild.build({
  entryPoints: [path.join(projectRoot, "src", "ai", "index.ts")],
  bundle: true,
  format: "esm",
  outfile: compiledAiPath,
  target: "es2022",
  external: ["cloudflare:workers"],
});

const {
  loadAIConfig,
  resolveLLMEndpoint,
  LLMTransport,
  KeyPool,
  AIClient,
  OpenAICompatibleProvider,
  ToolRegistry,
  AuthenticationError,
  RateLimitError,
  TimeoutError,
  UpstreamFailureError,
  InvalidRequestError,
  InvalidModelError,
  ProxyError,
  MalformedResponseError,
  AllKeysExhaustedError,
} = await import(`file://${compiledAiPath}?t=${Date.now()}`);

test("Stage 4 AI: Direct Mode vs Proxy Mode Routing Matrix", async (t) => {
  await t.test("Direct mode (LLM_PROXY_ENABLED=false): calls LLM_BASE_URL, proxy is NEVER called", () => {
    const config = loadAIConfig({
      LLM_PROVIDER: "openrouter",
      LLM_BASE_URL: "https://openrouter.ai/api/v1",
      LLM_PROXY_ENABLED: "false",
      LLM_PROXY_URL: "https://proxy.internal.example/v1",
      LLM_API_KEY: "sk-test-1234",
    });

    const endpoint = resolveLLMEndpoint("/chat/completions", config);
    assert.equal(endpoint.isProxy, false);
    assert.equal(endpoint.url, "https://openrouter.ai/api/v1/chat/completions");
    assert.ok(!endpoint.url.includes("proxy.internal.example"));
  });

  await t.test("Proxy mode (LLM_PROXY_ENABLED=true): calls LLM_PROXY_URL, direct endpoint is NOT called", () => {
    const config = loadAIConfig({
      LLM_PROVIDER: "openrouter",
      LLM_BASE_URL: "https://openrouter.ai/api/v1",
      LLM_PROXY_ENABLED: "true",
      LLM_PROXY_URL: "https://proxy.internal.example/v1",
      LLM_API_KEY: "sk-test-1234",
    });

    const endpoint = resolveLLMEndpoint("/chat/completions", config);
    assert.equal(endpoint.isProxy, true);
    assert.equal(endpoint.url, "https://proxy.internal.example/v1/chat/completions");
    assert.ok(!endpoint.url.includes("openrouter.ai"));
  });

  await t.test("Proxy mode without LLM_PROXY_URL throws ProxyError", () => {
    const config = loadAIConfig({
      LLM_PROXY_ENABLED: "true",
      LLM_PROXY_URL: "",
      LLM_API_KEY: "sk-test-1234",
    });

    assert.throws(() => resolveLLMEndpoint("/chat/completions", config), (err) => {
      return err instanceof ProxyError && err.message.includes("LLM_PROXY_URL is not configured");
    });
  });

  await t.test("Direct fetch verified: proxy mock is never reached in direct mode", async () => {
    const directCalled = [];
    const proxyCalled = [];

    const mockFetch = async (url, opts) => {
      if (url.includes("proxy.internal.example")) {
        proxyCalled.push(url);
        return new Response("proxy", { status: 500 });
      }
      directCalled.push(url);
      return new Response(
        JSON.stringify({
          choices: [{ message: { content: "Direct response", role: "assistant" } }],
          usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15 },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    };

    const config = loadAIConfig({
      LLM_PROXY_ENABLED: "false",
      LLM_PROXY_URL: "https://proxy.internal.example/v1",
      LLM_BASE_URL: "https://direct.upstream.example/v1",
      LLM_API_KEY: "sk-direct-key",
    });

    const transport = new LLMTransport(config, { fetchFn: mockFetch });
    const provider = new OpenAICompatibleProvider("test", "test-model", transport);

    const res = await provider.generate(
      [{ role: "user", content: "hello" }],
      {},
      "sk-direct-key"
    );

    assert.equal(res.content, "Direct response");
    assert.equal(directCalled.length, 1);
    assert.equal(proxyCalled.length, 0, "Proxy MUST NEVER be called when proxy is disabled");
    assert.equal(directCalled[0], "https://direct.upstream.example/v1/chat/completions");
  });

  await t.test("Proxy fetch verified: direct mock is never reached in proxy mode", async () => {
    const directCalled = [];
    const proxyCalled = [];

    const mockFetch = async (url, opts) => {
      if (url.includes("direct.upstream.example")) {
        directCalled.push(url);
        return new Response("direct", { status: 500 });
      }
      proxyCalled.push(url);
      return new Response(
        JSON.stringify({
          choices: [{ message: { content: "Proxy response", role: "assistant" } }],
          usage: { prompt_tokens: 12, completion_tokens: 6, total_tokens: 18 },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    };

    const config = loadAIConfig({
      LLM_PROXY_ENABLED: "true",
      LLM_PROXY_URL: "https://proxy.internal.example/v1",
      LLM_BASE_URL: "https://direct.upstream.example/v1",
      LLM_API_KEY: "sk-proxy-key",
      LLM_PROXY_API_KEY: "sec-proxy-token",
    });

    const transport = new LLMTransport(config);
    const provider = new OpenAICompatibleProvider("test", "test-model", transport);

    // Provide custom fetch via transport
    const client = new AIClient(config, new KeyPool(["sk-proxy-key"]), transport, provider);

    // Call through transport
    const res = await transport.post("/chat/completions", {
      body: JSON.stringify({ messages: [] }),
      fetchFn: mockFetch,
    });

    assert.equal(res.isProxy, true);
    assert.equal(proxyCalled.length, 1);
    assert.equal(directCalled.length, 0, "Direct endpoint MUST NOT be called when proxy is enabled");
    assert.equal(proxyCalled[0], "https://proxy.internal.example/v1/chat/completions");
  });
});

test("Stage 4 AI: Key Pool & Multi-Key Rotation", async (t) => {
  await t.test("Round-robin rotation between multiple keys", () => {
    const pool = new KeyPool(["sk-key-1", "sk-key-2", "sk-key-3"]);
    assert.equal(pool.size, 3);
    assert.equal(pool.availableCount, 3);

    const k1 = pool.getKey();
    const k2 = pool.getKey();
    const k3 = pool.getKey();
    const k4 = pool.getKey();

    assert.equal(k1.key, "sk-key-1");
    assert.equal(k2.key, "sk-key-2");
    assert.equal(k3.key, "sk-key-3");
    assert.equal(k4.key, "sk-key-1"); // wraps back
  });

  await t.test("Rate limited key (429) enters cooldown and rotates to next available key", () => {
    const pool = new KeyPool(["sk-key-1", "sk-key-2"], { defaultCooldownMs: 5000 });
    const k1 = pool.getKey();
    assert.equal(k1.key, "sk-key-1");

    pool.markRateLimited(k1.key, 10000);
    assert.equal(pool.availableCount, 1);

    const next = pool.getKey();
    assert.equal(next.key, "sk-key-2");

    // Second call should still be key-2 because key-1 is in cooldown
    const next2 = pool.getKey();
    assert.equal(next2.key, "sk-key-2");
  });

  await t.test("Authentication failure (401/403) permanently disables key", () => {
    const pool = new KeyPool(["sk-bad-key", "sk-good-key"]);
    pool.markInvalid("sk-bad-key");

    assert.equal(pool.availableCount, 1);
    const k = pool.getKey();
    assert.equal(k.key, "sk-good-key");

    // Still only good key available
    const k2 = pool.getKey();
    assert.equal(k2.key, "sk-good-key");
  });

  await t.test("Throws AllKeysExhaustedError when all keys are unavailable", () => {
    const pool = new KeyPool(["sk-single-key"]);
    pool.markRateLimited("sk-single-key", 5000);

    assert.equal(pool.hasAvailableKey(), false);
    assert.throws(
      () => pool.getKey(),
      (err) => err instanceof AllKeysExhaustedError && err.retryAfterMs > 0
    );
  });

  await t.test("Keys are masked and not exposed in masked representations", () => {
    const pool = new KeyPool(["sk-secret-token-12345"]);
    const k = pool.getKey();
    assert.equal(k.masked, "...2345");
    assert.ok(!k.masked.includes("secret"));
  });
});

test("Stage 4 AI: Client Bounded Retries & Error Handling", async (t) => {
  await t.test("Rotates to key 2 on rate limit and succeeds", async () => {
    const keyCalls = [];

    const mockFetch = async (url, opts) => {
      const auth = opts.headers["Authorization"];
      keyCalls.push(auth);

      if (auth.includes("sk-key-1")) {
        return new Response("Rate limited", {
          status: 429,
          headers: { "Retry-After": "2" },
        });
      }

      return new Response(
        JSON.stringify({
          choices: [{ message: { content: "Success with key 2" } }],
          usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15 },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    };

    const config = loadAIConfig({
      LLM_API_KEYS: "sk-key-1,sk-key-2",
      LLM_MAX_RETRIES: 2,
    });

    const transport = new LLMTransport(config, { fetchFn: mockFetch });
    const pool = new KeyPool(["sk-key-1", "sk-key-2"]);
    const provider = new OpenAICompatibleProvider("openrouter", config.model, transport);
    const client = new AIClient(config, pool, transport, provider);

    const res = await client.generate([{ role: "user", content: "test" }]);
    assert.equal(res.content, "Success with key 2");
    assert.equal(keyCalls.length, 2);
    assert.ok(keyCalls[0].includes("sk-key-1"));
    assert.ok(keyCalls[1].includes("sk-key-2"));
  });

  await t.test("Does not retry non-retryable 400 Bad Request error", async () => {
    let callCount = 0;

    const mockFetch = async () => {
      callCount++;
      return new Response("Invalid request parameter", { status: 400 });
    };

    const config = loadAIConfig({
      LLM_API_KEYS: "sk-key-1,sk-key-2",
      LLM_MAX_RETRIES: 3,
    });

    const transport = new LLMTransport(config, { fetchFn: mockFetch });
    const pool = new KeyPool(["sk-key-1", "sk-key-2"]);
    const provider = new OpenAICompatibleProvider("openrouter", config.model, transport);
    const client = new AIClient(config, pool, transport, provider);

    await assert.rejects(
      async () => client.generate([{ role: "user", content: "test" }]),
      (err) => err instanceof InvalidRequestError
    );

    assert.equal(callCount, 1, "Must not retry invalid 400 request");
  });

  await t.test("Proxy 502 Bad Gateway throws ProxyError without retrying key", async () => {
    let callCount = 0;

    const mockFetch = async () => {
      callCount++;
      return new Response("Gateway error", { status: 502 });
    };

    const config = loadAIConfig({
      LLM_PROXY_ENABLED: "true",
      LLM_PROXY_URL: "https://proxy.internal/v1",
      LLM_API_KEYS: "sk-key-1,sk-key-2",
      LLM_MAX_RETRIES: 2,
    });

    const transport = new LLMTransport(config, { fetchFn: mockFetch });
    const client = new AIClient(config, new KeyPool(["sk-key-1", "sk-key-2"]), transport);

    await assert.rejects(
      async () => client.generate([{ role: "user", content: "test" }]),
      (err) => err instanceof ProxyError && err.statusCode === 502
    );

    assert.equal(callCount, 1, "Proxy errors should throw immediately without burning keys");
  });

  await t.test("Throws TimeoutError on slow response", async () => {
    const mockFetch = async (url, opts) => {
      return new Promise((resolve, reject) => {
        const timeout = setTimeout(() => {
          resolve(new Response(JSON.stringify({ choices: [{ message: { content: "late" } }] })));
        }, 500);

        opts.signal.addEventListener("abort", () => {
          clearTimeout(timeout);
          const abortErr = new Error("aborted");
          abortErr.name = "AbortError";
          reject(abortErr);
        });
      });
    };

    const config = loadAIConfig({
      LLM_API_KEY: "sk-test",
      LLM_TIMEOUT_MS: 50,
      LLM_MAX_RETRIES: 0,
    });

    const transport = new LLMTransport(config, { fetchFn: mockFetch });
    const client = new AIClient(config, new KeyPool(["sk-test"]), transport);

    await assert.rejects(
      async () => client.generate([{ role: "user", content: "test" }]),
      (err) => err instanceof TimeoutError
    );
  });
});

test("Stage 4 AI: Provider Payload & Tool Calling Parsing", async (t) => {
  await t.test("Parses tool calls from model assistant response", async () => {
    const mockResponse = {
      choices: [
        {
          message: {
            role: "assistant",
            content: null,
            tool_calls: [
              {
                id: "call_123",
                type: "function",
                function: {
                  name: "get_crypto_price",
                  arguments: JSON.stringify({ symbol: "BTC" }),
                },
              },
            ],
          },
        },
      ],
      usage: { prompt_tokens: 45, completion_tokens: 15, total_tokens: 60 },
    };

    const transport = {
      async post() {
        return {
          status: 200,
          headers: new Headers(),
          bodyText: JSON.stringify(mockResponse),
          isProxy: false,
        };
      },
    };

    const provider = new OpenAICompatibleProvider("openrouter", "meta-llama/llama-3.3-70b-instruct", transport);
    const result = await provider.generate(
      [{ role: "user", content: "price of BTC?" }],
      {
        tools: [
          {
            name: "get_crypto_price",
            description: "get crypto price",
            parameters: {
              type: "object",
              properties: { symbol: { type: "string" } },
              required: ["symbol"],
            },
          },
        ],
      },
      "sk-test"
    );

    assert.ok(result.toolCalls);
    assert.equal(result.toolCalls.length, 1);
    assert.equal(result.toolCalls[0].id, "call_123");
    assert.equal(result.toolCalls[0].name, "get_crypto_price");
    assert.equal(result.toolCalls[0].arguments.symbol, "BTC");
    assert.equal(result.usage.tokensIn, 45);
    assert.equal(result.usage.tokensOut, 15);
    assert.equal(result.usage.totalTokens, 60);
  });

  await t.test("Throws MalformedResponseError on invalid JSON response", async () => {
    const transport = {
      async post() {
        return {
          status: 200,
          headers: new Headers(),
          bodyText: "Internal Server Crashed without JSON",
          isProxy: false,
        };
      },
    };

    const provider = new OpenAICompatibleProvider("openrouter", "meta-llama", transport);
    await assert.rejects(
      async () => provider.generate([{ role: "user", content: "test" }], {}, "sk-key"),
      (err) => err instanceof MalformedResponseError
    );
  });
});

test("Stage 4 AI: Tool Registry", async (t) => {
  const registry = new ToolRegistry();

  const mathTool = {
    name: "calculate",
    description: "Safely evaluates math expressions",
    parameters: {
      type: "object",
      properties: {
        expression: { type: "string" },
      },
      required: ["expression"],
    },
    async execute(args) {
      if (args.expression === "2+2") {
        return { success: true, data: { result: 4 } };
      }
      return { success: false, error: "Unsupported expression" };
    },
  };

  registry.register(mathTool);

  await t.test("Tool registration and lookup", () => {
    assert.equal(registry.has("calculate"), true);
    assert.equal(registry.has("unknown_tool"), false);
    assert.equal(registry.get("calculate")?.name, "calculate");

    const definitions = registry.listDefinitions();
    assert.equal(definitions.length, 1);
    assert.equal(definitions[0].name, "calculate");
    assert.deepEqual(definitions[0].parameters.required, ["expression"]);
  });

  await t.test("Valid tool execution succeeds", async () => {
    const res = await registry.execute("calculate", { expression: "2+2" });
    assert.equal(res.success, true);
    assert.equal(res.data?.result, 4);
  });

  await t.test("Missing required argument fails validation without executing", async () => {
    const res = await registry.execute("calculate", {});
    assert.equal(res.success, false);
    assert.ok(res.error?.includes("Missing required parameter 'expression'"));
  });

  await t.test("Non-object arguments rejected", async () => {
    const res = await registry.execute("calculate", "string_not_obj");
    assert.equal(res.success, false);
    assert.ok(res.error?.includes("expected a JSON object"));
  });

  await t.test("Unknown tool rejected", async () => {
    const res = await registry.execute("non_existent_tool", {});
    assert.equal(res.success, false);
    assert.ok(res.error?.includes("Unknown tool"));
  });

  await t.test("Duplicate registration throws error", () => {
    assert.throws(
      () => registry.register(mathTool),
      (err) => err.message.includes("already registered")
    );
  });
});
