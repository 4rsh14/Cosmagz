import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const projectRoot = path.resolve(__dirname, "..");

const compiledToolsPath = "/tmp/opencode/compiled_tools.mjs";
await esbuild.build({
  entryPoints: [path.join(projectRoot, "src", "ai", "tools", "index.ts")],
  bundle: true,
  format: "esm",
  outfile: compiledToolsPath,
  target: "es2022",
  external: ["cloudflare:workers"],
});

const {
  CalculatorTool,
  WeatherTool,
  WikiTool,
  CryptoPriceTool,
  IranPriceTool,
  WebSearchTool,
  WebFetchTool,
  createDefaultToolRegistry,
  safeCalculate,
  isPrivateOrRestrictedHost,
  validateUrlForSsrf,
} = await import(`file://${compiledToolsPath}?t=${Date.now()}`);

test("Stage 5 Tools: Calculator", async (t) => {
  const calc = new CalculatorTool();

  await t.test("Valid expressions", async () => {
    assert.equal(safeCalculate("2 + 2"), 4);
    assert.equal(safeCalculate("(2 + 3) * sqrt(16)"), 20);
    assert.equal(safeCalculate("2 ** 10"), 1024);
    assert.equal(safeCalculate("10 // 3"), 3);
    assert.equal(safeCalculate("10 % 3"), 1);
    assert.equal(safeCalculate("log10(100)"), 2);
    assert.equal(safeCalculate("pi"), Math.PI);

    const res = await calc.execute({ expression: "(2+3)*sqrt(16)" });
    assert.equal(res.success, true);
    assert.equal(res.data?.result, 20);
    assert.ok(res.data?.formatted.includes("`20`"));
  });

  await t.test("Division by zero returns structured error", async () => {
    const res = await calc.execute({ expression: "10 / 0" });
    assert.equal(res.success, false);
    assert.ok(res.error?.includes("تقسیم بر صفر"));
  });

  await t.test("Malformed syntax returns structured error", async () => {
    const res = await calc.execute({ expression: "2 + * 3" });
    assert.equal(res.success, false);
    assert.ok(res.error?.includes("خطای محاسبه"));
  });

  await t.test("Malicious or unauthorized tokens are rejected", async () => {
    const res1 = await calc.execute({ expression: "process.exit(1)" });
    assert.equal(res1.success, false);

    const res2 = await calc.execute({ expression: "console.log('pwned')" });
    assert.equal(res2.success, false);

    const res3 = await calc.execute({ expression: "require('fs')" });
    assert.equal(res3.success, false);
  });

  await t.test("Power limit prevents exponential resource exhaustion", async () => {
    const res = await calc.execute({ expression: "2 ** 100000" });
    assert.equal(res.success, false);
    assert.ok(res.error?.includes("توان بیش از حد مجاز"));
  });
});

test("Stage 5 Tools: Weather", async (t) => {
  await t.test("Successful geocoding and forecast", async () => {
    const mockFetch = async (url) => {
      if (url.includes("geocoding-api.open-meteo.com")) {
        return new Response(
          JSON.stringify({
            results: [{ name: "تهران", country: "ایران", latitude: 35.68, longitude: 51.38 }],
          }),
          { status: 200 }
        );
      }
      if (url.includes("api.open-meteo.com/v1/forecast")) {
        return new Response(
          JSON.stringify({
            current: {
              temperature_2m: 24.5,
              relative_humidity_2m: 35,
              wind_speed_10m: 12.0,
              weather_code: 0,
            },
          }),
          { status: 200 }
        );
      }
      return new Response("Not found", { status: 404 });
    };

    const tool = new WeatherTool({ fetchFn: mockFetch });
    const res = await tool.execute({ city: "تهران" });

    assert.equal(res.success, true);
    assert.equal(res.data?.city, "تهران");
    assert.equal(res.data?.temperature, 24.5);
    assert.ok(res.data?.formatted.includes("صاف و آفتابی"));
    assert.ok(res.data?.formatted.includes("24.5°C"));
  });

  await t.test("City not found returns structured error", async () => {
    const mockFetch = async () => new Response(JSON.stringify({ results: [] }), { status: 200 });
    const tool = new WeatherTool({ fetchFn: mockFetch });
    const res = await tool.execute({ city: "NonExistentCityXYZ" });

    assert.equal(res.success, false);
    assert.ok(res.error?.includes("یافت نشد"));
  });

  await t.test("Upstream failure returns structured error", async () => {
    const mockFetch = async () => new Response("Internal Server Error", { status: 500 });
    const tool = new WeatherTool({ fetchFn: mockFetch });
    const res = await tool.execute({ city: "Tehran" });

    assert.equal(res.success, false);
    assert.ok(res.error?.includes("failed with status 500"));
  });
});

test("Stage 5 Tools: Wikipedia", async (t) => {
  await t.test("Successful search and summary lookup", async () => {
    const mockFetch = async (url) => {
      if (url.includes("action=query")) {
        return new Response(
          JSON.stringify({
            query: { search: [{ title: "آلبرت اینشتین", snippet: "فیزیک‌دان نظری" }] },
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/rest_v1/page/summary/")) {
        return new Response(
          JSON.stringify({
            extract: "آلبرت اینشتین فیزیک‌دان نظری آلمانی بود.",
            content_urls: { desktop: { page: "https://fa.wikipedia.org/wiki/Albert_Einstein" } },
          }),
          { status: 200 }
        );
      }
      return new Response("Not found", { status: 404 });
    };

    const tool = new WikiTool({ fetchFn: mockFetch });
    const res = await tool.execute({ query: "اینشتین" });

    assert.equal(res.success, true);
    assert.equal(res.data?.title, "آلبرت اینشتین");
    assert.ok(res.data?.formatted.includes("آلبرت اینشتین فیزیک‌دان"));
    assert.ok(res.data?.formatted.includes("https://fa.wikipedia.org/wiki/Albert_Einstein"));
  });

  await t.test("No results found returns friendly message", async () => {
    const mockFetch = async () => new Response(JSON.stringify({ query: { search: [] } }), { status: 200 });
    const tool = new WikiTool({ fetchFn: mockFetch });
    const res = await tool.execute({ query: "qwertyuiopasdfghjkl" });

    assert.equal(res.success, false);
    assert.ok(res.error?.includes("یافت نشد"));
  });

  await t.test("Upstream failure returns error", async () => {
    const mockFetch = async () => new Response("Bad Gateway", { status: 502 });
    const tool = new WikiTool({ fetchFn: mockFetch });
    const res = await tool.execute({ query: "Tehran" });

    assert.equal(res.success, false);
    assert.ok(res.error?.includes("failed with status 502"));
  });
});

test("Stage 5 Tools: Crypto & Iran Market Prices", async (t) => {
  await t.test("Crypto price lookup with CoinGecko formatting", async () => {
    const mockFetch = async (url) => {
      assert.ok(url.includes("api.coingecko.com"));
      return new Response(
        JSON.stringify({
          bitcoin: { usd: 95000, usd_24h_change: 2.5 },
          ethereum: { usd: 3450.2, usd_24h_change: -1.2 },
        }),
        { status: 200 }
      );
    };

    const tool = new CryptoPriceTool({ fetchFn: mockFetch });
    const res = await tool.execute({ symbols: ["btc", "eth"] });

    assert.equal(res.success, true);
    assert.ok(res.data?.formatted.includes("`BTC`: `$95,000` (🟢 +2.5%)"));
    assert.ok(res.data?.formatted.includes("`ETH`: `$3,450.20` (🔴 -1.2%)"));
  });

  await t.test("Crypto unknown symbols rejected", async () => {
    const tool = new CryptoPriceTool();
    const res = await tool.execute({ symbols: ["fakecoin123"] });
    assert.equal(res.success, false);
    assert.ok(res.error?.includes("ارز پشتیبانی نمی‌شود"));
  });

  await t.test("Iran TGJU market price lookup and Toman conversion", async () => {
    const mockFetch = async (url) => {
      assert.ok(url.includes("call1.tgju.org"));
      return new Response(
        JSON.stringify({
          current: {
            price_dollar_rl: { p: "650,000", dp: "1.5" },
            geram18: { p: "45,000,000", dp: "-0.5" },
          },
        }),
        { status: 200 }
      );
    };

    const tool = new IranPriceTool({ fetchFn: mockFetch });
    const res = await tool.execute({ items: ["dollar", "طلا"] });

    assert.equal(res.success, true);
    // 650,000 rials = 65,000 tomans
    assert.ok(res.data?.formatted.includes("دلار: `65,000` تومان (🟢 +1.5%)"));
    // 45,000,000 rials = 4,500,000 tomans
    assert.ok(res.data?.formatted.includes("طلای ۱۸ عیار: `4,500,000` تومان (🔴 -0.5%)"));
  });

  await t.test("Iran market service unavailable", async () => {
    const mockFetch = async () => new Response(JSON.stringify({}), { status: 200 });
    const tool = new IranPriceTool({ fetchFn: mockFetch });
    const res = await tool.execute({ items: ["dollar"] });

    assert.equal(res.success, false);
    assert.ok(res.error?.includes("unavailable"));
  });
});

test("Stage 5 Tools: SSRF-Safe WebFetch & WebSearch", async (t) => {
  await t.test("SSRF Host validation rejects private and restricted hosts", () => {
    assert.equal(isPrivateOrRestrictedHost("localhost"), true);
    assert.equal(isPrivateOrRestrictedHost("sub.localhost"), true);
    assert.equal(isPrivateOrRestrictedHost("127.0.0.1"), true);
    assert.equal(isPrivateOrRestrictedHost("127.1.2.3"), true);
    assert.equal(isPrivateOrRestrictedHost("10.0.0.1"), true);
    assert.equal(isPrivateOrRestrictedHost("172.16.0.1"), true);
    assert.equal(isPrivateOrRestrictedHost("172.31.255.255"), true);
    assert.equal(isPrivateOrRestrictedHost("192.168.1.1"), true);
    assert.equal(isPrivateOrRestrictedHost("169.254.169.254"), true); // AWS/GCP metadata
    assert.equal(isPrivateOrRestrictedHost("metadata.google.internal"), true);
    assert.equal(isPrivateOrRestrictedHost("instance-data"), true);
    assert.equal(isPrivateOrRestrictedHost("0.0.0.0"), true);
    assert.equal(isPrivateOrRestrictedHost("::1"), true);
    assert.equal(isPrivateOrRestrictedHost("fe80::1"), true);
    assert.equal(isPrivateOrRestrictedHost("fc00::1"), true);
    // Integer / Hex representations
    assert.equal(isPrivateOrRestrictedHost("2130706433"), true); // 127.0.0.1 in decimal
    assert.equal(isPrivateOrRestrictedHost("0x7f000001"), true); // 127.0.0.1 in hex

    // Public hostnames must be allowed
    assert.equal(isPrivateOrRestrictedHost("example.com"), false);
    assert.equal(isPrivateOrRestrictedHost("api.github.com"), false);
    assert.equal(isPrivateOrRestrictedHost("cloudflare.com"), false);
  });

  await t.test("WebFetch blocks non-HTTP protocols", async () => {
    const tool = new WebFetchTool();
    const res1 = await tool.execute({ url: "ftp://ftp.example.com/file" });
    assert.equal(res1.success, false);
    assert.ok(res1.error?.includes("Only HTTP/HTTPS"));

    const res2 = await tool.execute({ url: "file:///etc/passwd" });
    assert.equal(res2.success, false);
    assert.ok(res2.error?.includes("Only HTTP/HTTPS"));
  });

  await t.test("WebFetch blocks localhost and private IPs before making network calls", async () => {
    let fetchCalled = false;
    const mockFetch = async () => {
      fetchCalled = true;
      return new Response("pwned");
    };

    const tool = new WebFetchTool({ fetchFn: mockFetch });

    const testUrls = [
      "http://localhost:8080",
      "http://127.0.0.1/admin",
      "http://192.168.1.1/router",
      "http://10.0.0.1/internal",
      "http://169.254.169.254/latest/meta-data",
      "http://metadata.google.internal/computeMetadata",
    ];

    for (const url of testUrls) {
      const res = await tool.execute({ url });
      assert.equal(res.success, false);
      assert.ok(res.error?.includes("Access to private or internal"));
    }

    assert.equal(fetchCalled, false, "fetch() must NEVER be called for SSRF-blocked URLs");
  });

  await t.test("WebFetch blocks malicious redirect to internal IP", async () => {
    const mockFetch = async (url) => {
      if (url === "https://public.example.com/redirect-to-metadata") {
        return new Response(null, {
          status: 302,
          headers: { Location: "http://169.254.169.254/latest/meta-data" },
        });
      }
      return new Response("should not reach here");
    };

    const tool = new WebFetchTool({ fetchFn: mockFetch });
    const res = await tool.execute({ url: "https://public.example.com/redirect-to-metadata" });

    assert.equal(res.success, false);
    assert.ok(res.error?.includes("Access to private or internal"));
  });

  await t.test("WebFetch successfully retrieves public URL content", async () => {
    const mockFetch = async (url) => {
      return new Response("Hello Public Web World!", {
        status: 200,
        headers: { "Content-Type": "text/plain" },
      });
    };

    const tool = new WebFetchTool({ fetchFn: mockFetch });
    const res = await tool.execute({ url: "https://example.com/hello" });

    assert.equal(res.success, true);
    assert.equal(res.data?.content, "Hello Public Web World!");
    assert.equal(res.data?.truncated, false);
  });

  await t.test("WebFetch truncates oversized content", async () => {
    const mockFetch = async () => {
      return new Response("A".repeat(100), {
        status: 200,
        headers: { "Content-Type": "text/plain" },
      });
    };

    const tool = new WebFetchTool({ fetchFn: mockFetch, maxBytes: 20 });
    const res = await tool.execute({ url: "https://example.com/large" });

    assert.equal(res.success, true);
    assert.equal(res.data?.truncated, true);
    assert.ok(res.data?.content.includes("[… content truncated …]"));
  });

  await t.test("WebSearch parses DuckDuckGo result links", async () => {
    const sampleHtml = `
      <a class="result-link" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Ftest">Test Result Title</a>
      <a class="result-link" href="https://example.org/second">Second <b>Result</b></a>
    `;

    const mockFetch = async () => new Response(sampleHtml, { status: 200 });
    const tool = new WebSearchTool({ fetchFn: mockFetch });
    const res = await tool.execute({ query: "test query" });

    assert.equal(res.success, true);
    assert.equal(res.data?.results.length, 2);
    assert.equal(res.data?.results[0].title, "Test Result Title");
    assert.equal(res.data?.results[0].url, "https://example.com/test");
  });
});

test("Stage 5 Tools: Default Tool Registry", () => {
  const registry = createDefaultToolRegistry();
  const names = registry.list().map((t) => t.name);

  assert.ok(names.includes("calculator"));
  assert.ok(names.includes("weather"));
  assert.ok(names.includes("wikipedia"));
  assert.ok(names.includes("crypto_price"));
  assert.ok(names.includes("iran_price"));
  assert.ok(names.includes("web_search"));
  assert.ok(names.includes("web_fetch"));
  assert.equal(names.length, 7);

  const defs = registry.listDefinitions();
  assert.equal(defs.length, 7);
  for (const def of defs) {
    assert.ok(def.name);
    assert.ok(def.description);
    assert.ok(def.parameters);
  }
});
