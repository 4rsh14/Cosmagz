import { AITool, ToolExecutionContext, ToolResult } from "./registry";

export class WikiTool implements AITool {
  readonly name = "wikipedia";
  readonly description =
    "Search Persian Wikipedia (fa.wikipedia.org). Returns article title, summary, " +
    "and link. Use when user asks for definitions, historical facts, or encyclopedic information.";

  readonly parameters = {
    type: "object" as const,
    properties: {
      query: {
        type: "string",
        description: "The topic to search for",
      },
    },
    required: ["query"],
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
    const query = typeof args.query === "string" ? args.query.trim() : "";
    if (!query) {
      return { success: false, error: "Query parameter is required." };
    }

    try {
      // 1. Search Wikipedia
      const searchUrl = `https://fa.wikipedia.org/w/api.php?action=query&list=search&srsearch=${encodeURIComponent(
        query
      )}&format=json&srlimit=1`;

      const searchRes = await this.fetchWithTimeout(searchUrl);
      if (!searchRes.ok) {
        return {
          success: false,
          error: `Wikipedia search failed with status ${searchRes.status}`,
        };
      }

      const searchData = (await searchRes.json()) as {
        query?: {
          search?: Array<{ title: string; snippet?: string }>;
        };
      };

      const hits = searchData.query?.search;
      if (!hits || hits.length === 0) {
        return {
          success: false,
          error: `مقاله‌ای برای '${query}' در ویکی‌پدیا یافت نشد.`,
        };
      }

      const title = hits[0].title;

      // 2. Fetch page summary
      const encodedTitle = encodeURIComponent(title.replace(/\s+/g, "_"));
      const summaryUrl = `https://fa.wikipedia.org/api/rest_v1/page/summary/${encodedTitle}`;

      const summaryRes = await this.fetchWithTimeout(summaryUrl);
      if (!summaryRes.ok) {
        return {
          success: false,
          error: `Failed to fetch article summary with status ${summaryRes.status}`,
        };
      }

      const summaryData = (await summaryRes.json()) as {
        extract?: string;
        content_urls?: {
          desktop?: {
            page?: string;
          };
        };
      };

      const extract = (summaryData.extract || "").trim().slice(0, 1500);
      const link = summaryData.content_urls?.desktop?.page || `https://fa.wikipedia.org/wiki/${encodedTitle}`;

      const parts: string[] = [`📚 *${title}*`];
      if (extract) parts.push(extract);
      if (link) parts.push(`🔗 پیوند مقاله: ${link}`);

      return {
        success: true,
        data: {
          title,
          extract,
          url: link,
          formatted: parts.join("\n\n"),
        },
      };
    } catch (err) {
      return {
        success: false,
        error: `Wikipedia request failed: ${err instanceof Error ? err.message : String(err)}`,
      };
    }
  }

  private async fetchWithTimeout(url: string): Promise<Response> {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), this.timeoutMs);
    try {
      return await this.fetchFn(url, {
        headers: { "User-Agent": "cosmagz-bot/1.0" },
        signal: controller.signal,
      });
    } finally {
      clearTimeout(timeoutId);
    }
  }
}
