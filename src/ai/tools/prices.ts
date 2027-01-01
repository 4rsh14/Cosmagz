import { AITool, ToolExecutionContext, ToolResult } from "./registry";

const TGJU_KEYS: Record<string, string> = {
  dollar: "price_dollar_rl",
  eur: "price_eur",
  tether: "crypto-tether",
  geram18: "geram18",
  mesghal: "mesghal",
  sekee: "sekee", // سکه امامی
  sekeb: "sekeb", // سکه بهار آزادی
  nim: "nim", // نیم‌سکه
  rob: "rob", // ربع‌سکه
};

const FA_NAMES: Record<string, string> = {
  dollar: "دلار",
  eur: "یورو",
  tether: "تتر",
  geram18: "طلای ۱۸ عیار",
  mesghal: "مثقال طلا",
  sekee: "سکه امامی",
  sekeb: "سکه بهار آزادی",
  nim: "نیم‌سکه",
  rob: "ربع‌سکه",
};

const IRAN_ITEM_ALIASES: Record<string, string[]> = {
  dollar: ["dollar"],
  usd: ["dollar"],
  دلار: ["dollar"],
  eur: ["eur"],
  euro: ["eur"],
  یورو: ["eur"],
  tether: ["tether"],
  usdt: ["tether"],
  تتر: ["tether"],
  gold: ["geram18", "mesghal", "sekee", "sekeb", "nim", "rob"],
  طلا: ["geram18", "mesghal", "sekee", "sekeb", "nim", "rob"],
  "طلا و سکه": ["geram18", "mesghal", "sekee", "sekeb", "nim", "rob"],
  geram18: ["geram18"],
  "18k": ["geram18"],
  "طلای ۱۸ عیار": ["geram18"],
  "طلای 18 عیار": ["geram18"],
  "طلای ۱۸": ["geram18"],
  "طلای 18": ["geram18"],
  "گرم طلا": ["geram18"],
  mesghal: ["mesghal"],
  مسقال: ["mesghal"],
  مثقال: ["mesghal"],
  coin: ["sekee", "sekeb", "nim", "rob"],
  coins: ["sekee", "sekeb", "nim", "rob"],
  سکه: ["sekee", "sekeb", "nim", "rob"],
  "سکه‌ها": ["sekee", "sekeb", "nim", "rob"],
  sekee: ["sekee"],
  "سکه امامی": ["sekee"],
  امامی: ["sekee"],
  sekeb: ["sekeb"],
  "سکه بهار آزادی": ["sekeb"],
  "بهار آزادی": ["sekeb"],
  بهار: ["sekeb"],
  nim: ["nim"],
  نیم: ["nim"],
  "نیم‌سکه": ["nim"],
  "نیم سکه": ["nim"],
  rob: ["rob"],
  ربع: ["rob"],
  "ربع‌سکه": ["rob"],
  "ربع سکه": ["rob"],
  all: Object.keys(TGJU_KEYS),
  همه: Object.keys(TGJU_KEYS),
  بازار: Object.keys(TGJU_KEYS),
};

export class IranPriceTool implements AITool {
  readonly name = "iran_price";
  readonly description =
    "Get live market prices in Iran (Tomans) from TGJU for: dollar, eur, tether, " +
    "gold/طلا (geram18, mesghal), coins/سکه (sekee, sekeb, nim, rob). " +
    "Returns current price in Tomans and daily change percentage.";

  readonly parameters = {
    type: "object" as const,
    properties: {
      items: {
        type: "array",
        items: { type: "string" },
        description: "List of items (e.g. ['dollar', 'طلا', 'سکه', 'tether'])",
      },
    },
    required: ["items"],
  };

  private readonly fetchFn: typeof fetch;
  private readonly timeoutMs: number;

  constructor(options: { fetchFn?: typeof fetch; timeoutMs?: number } = {}) {
    this.fetchFn = options.fetchFn ?? fetch;
    this.timeoutMs = options.timeoutMs ?? 10_000;
  }

  async execute(
    args: Record<string, unknown>,
    _context?: ToolExecutionContext
  ): Promise<ToolResult> {
    const rawItems = Array.isArray(args.items) ? args.items : ["dollar"];

    const resolvedItems: string[] = [];
    for (const item of rawItems) {
      const cleaned = String(item).toLowerCase().trim();
      const targets = IRAN_ITEM_ALIASES[cleaned] || (cleaned in TGJU_KEYS ? [cleaned] : []);
      for (const target of targets) {
        if (target in TGJU_KEYS && !resolvedItems.includes(target)) {
          resolvedItems.push(target);
        }
      }
    }

    if (resolvedItems.length === 0) {
      resolvedItems.push("dollar");
    }

    try {
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), this.timeoutMs);
      let res: Response;
      try {
        res = await this.fetchFn("https://call1.tgju.org/ajax.json", {
          headers: { "User-Agent": "cosmagz-bot/1.0" },
          signal: controller.signal,
        });
      } finally {
        clearTimeout(timeoutId);
      }

      if (!res.ok) {
        return {
          success: false,
          error: `TGJU price service returned HTTP ${res.status}`,
        };
      }

      const data = (await res.json()) as {
        current?: Record<string, { p?: string | number; dp?: string | number }>;
      };

      if (!data || !data.current) {
        return {
          success: false,
          error: "Price service currently unavailable.",
        };
      }

      const current = data.current;
      const lines: string[] = [];

      for (const item of resolvedItems) {
        const key = TGJU_KEYS[item];
        if (!key || !(key in current)) continue;

        const row = current[key];
        try {
          const pStr = String(row.p ?? "0").replace(/,/g, "");
          const price = Math.floor(parseFloat(pStr) / 10);
          const dpStr = String(row.dp ?? "0").replace(/,/g, "");
          const change = parseFloat(dpStr) || 0;
          const arrow = change >= 0 ? "🟢 +" : "🔴 ";
          lines.push(
            `${FA_NAMES[item]}: \`${price.toLocaleString()}\` تومان (${arrow}${change}%)`
          );
        } catch {
          continue;
        }
      }

      if (lines.length === 0) {
        return { success: false, error: "موردی پیدا نشد." };
      }

      return {
        success: true,
        data: {
          items: resolvedItems,
          formatted: lines.join("\n"),
        },
      };
    } catch (err) {
      return {
        success: false,
        error: `Failed to fetch Iran prices: ${
          err instanceof Error ? err.message : String(err)
        }`,
      };
    }
  }
}

const COINS: Record<string, string> = {
  btc: "bitcoin",
  eth: "ethereum",
  sol: "solana",
  ton: "the-open-network",
  doge: "dogecoin",
  xrp: "ripple",
  bnb: "binancecoin",
  trx: "tron",
  ada: "cardano",
  link: "chainlink",
};

const CRYPTO_ALIASES: Record<string, string[]> = {
  btc: ["btc"],
  bitcoin: ["btc"],
  "بیت کوین": ["btc"],
  "بیت‌کوین": ["btc"],
  "بیتکوین": ["btc"],
  eth: ["eth"],
  ethereum: ["eth"],
  ether: ["eth"],
  اتریوم: ["eth"],
  sol: ["sol"],
  solana: ["sol"],
  سولانا: ["sol"],
  ton: ["ton"],
  toncoin: ["ton"],
  تون: ["ton"],
  تن: ["ton"],
  doge: ["doge"],
  dogecoin: ["doge"],
  دوج: ["doge"],
  "دوج کوین": ["doge"],
  "دوج‌کوین": ["doge"],
  xrp: ["xrp"],
  ripple: ["xrp"],
  ریپل: ["xrp"],
  bnb: ["bnb"],
  binance: ["bnb"],
  binancecoin: ["bnb"],
  بایننس: ["bnb"],
  trx: ["trx"],
  tron: ["trx"],
  ترون: ["trx"],
  ada: ["ada"],
  cardano: ["ada"],
  کاردانو: ["ada"],
  link: ["link"],
  chainlink: ["link"],
  "چین‌لینک": ["link"],
  "چین لینک": ["link"],
  all: Object.keys(COINS),
  crypto: ["btc", "eth", "sol", "ton", "doge"],
  کریپتو: ["btc", "eth", "sol", "ton", "doge"],
  "ارز دیجیتال": ["btc", "eth", "sol", "ton", "doge"],
};

export class CryptoPriceTool implements AITool {
  readonly name = "crypto_price";
  readonly description =
    "Get cryptocurrency prices from CoinGecko. Supports: btc, eth, sol, ton, doge, " +
    "xrp, bnb, trx, ada, link. Returns USD price and 24h change percentage.";

  readonly parameters = {
    type: "object" as const,
    properties: {
      symbols: {
        type: "array",
        items: { type: "string" },
        description: "List of crypto symbols (e.g. ['btc', 'eth', 'sol'])",
      },
    },
    required: ["symbols"],
  };

  private readonly fetchFn: typeof fetch;
  private readonly timeoutMs: number;

  constructor(options: { fetchFn?: typeof fetch; timeoutMs?: number } = {}) {
    this.fetchFn = options.fetchFn ?? fetch;
    this.timeoutMs = options.timeoutMs ?? 10_000;
  }

  async execute(
    args: Record<string, unknown>,
    _context?: ToolExecutionContext
  ): Promise<ToolResult> {
    const rawSymbols = Array.isArray(args.symbols) ? args.symbols : [];
    if (rawSymbols.length === 0) {
      return { success: false, error: "Symbols parameter is required." };
    }

    const resolvedSymbols: string[] = [];
    for (const s of rawSymbols) {
      const cleaned = String(s).toLowerCase().trim();
      const targets = CRYPTO_ALIASES[cleaned] || (cleaned in COINS ? [cleaned] : []);
      for (const target of targets) {
        if (target in COINS && !resolvedSymbols.includes(target)) {
          resolvedSymbols.push(target);
        }
      }
    }

    if (resolvedSymbols.length === 0) {
      return {
        success: false,
        error: `ارز پشتیبانی نمی‌شود. ارزهای مجاز: ${Object.keys(COINS).join(", ")}`,
      };
    }

    const ids = resolvedSymbols.map((s) => COINS[s]).join(",");
    const url = `https://api.coingecko.com/api/v3/simple/price?ids=${encodeURIComponent(
      ids
    )}&vs_currencies=usd&include_24hr_change=true`;

    try {
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), this.timeoutMs);
      let res: Response;
      try {
        res = await this.fetchFn(url, {
          headers: { "User-Agent": "cosmagz-bot/1.0" },
          signal: controller.signal,
        });
      } finally {
        clearTimeout(timeoutId);
      }

      if (!res.ok) {
        return {
          success: false,
          error: `CoinGecko API returned HTTP ${res.status}`,
        };
      }

      const data = (await res.json()) as Record<
        string,
        { usd?: number; usd_24h_change?: number }
      >;

      const lines: string[] = [];
      for (const symbol of resolvedSymbols) {
        const coinId = COINS[symbol];
        if (!coinId || !(coinId in data)) continue;

        const info = data[coinId];
        const usdPrice = info.usd ?? 0;
        const change = info.usd_24h_change ?? 0;

        let priceStr = "";
        if (usdPrice >= 1) {
          priceStr = `$${usdPrice.toLocaleString(undefined, {
            minimumFractionDigits: usdPrice === Math.floor(usdPrice) ? 0 : 2,
            maximumFractionDigits: 2,
          })}`;
        } else {
          priceStr = `$${usdPrice.toFixed(4)}`;
        }

        const arrow = change >= 0 ? "🟢 +" : "🔴 ";
        lines.push(`\`${symbol.toUpperCase()}\`: \`${priceStr}\` (${arrow}${change.toFixed(1)}%)`);
      }

      if (lines.length === 0) {
        return { success: false, error: "داده‌ای دریافت نشد." };
      }

      return {
        success: true,
        data: {
          symbols: resolvedSymbols,
          formatted: lines.join("\n"),
        },
      };
    } catch (err) {
      return {
        success: false,
        error: `Failed to fetch crypto prices: ${
          err instanceof Error ? err.message : String(err)
        }`,
      };
    }
  }
}
