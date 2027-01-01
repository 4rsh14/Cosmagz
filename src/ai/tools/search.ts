import { AITool, ToolExecutionContext, ToolResult } from "./registry";

function cleanDdgUrl(rawUrl: string): string {
  if (rawUrl.includes("uddg=")) {
    const match = rawUrl.match(/uddg=([^&]+)/);
    if (match) {
      try {
        return decodeURIComponent(match[1]);
      } catch {
        return match[1];
      }
    }
  }
  return rawUrl;
}

function unescapeHtml(str: string): string {
  return str
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&#x27;/g, "'");
}

export class WebSearchTool implements AITool {
  readonly name = "web_search";
  readonly description =
    "Search the web using DuckDuckGo. Returns up to 7 results with title and URL. " +
    "Use this when the user asks about current events, facts you don't know, or needs fresh information.";

  readonly parameters = {
    type: "object" as const,
    properties: {
      query: {
        type: "string",
        description: "The search query",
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
      let htmlText = "";
      // 1. Try DuckDuckGo Lite
      const liteUrl = `https://lite.duckduckgo.com/lite/?q=${encodeURIComponent(query)}`;
      const res = await this.fetchWithTimeout(liteUrl);

      if (res.ok) {
        htmlText = await res.text();
      } else {
        // Fallback to HTML version
        const htmlUrl = `https://html.duckduckgo.com/html/?q=${encodeURIComponent(query)}`;
        const fallbackRes = await this.fetchWithTimeout(htmlUrl);
        if (fallbackRes.ok) {
          htmlText = await fallbackRes.text();
        } else {
          return {
            success: false,
            error: `DuckDuckGo search failed with status ${res.status}`,
          };
        }
      }

      const results: Array<{ title: string; url: string }> = [];

      // Regex matching DDG result links
      const linkRegexes = [
        /<a[^>]+class="result-link"[^>]+href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/gi,
        /<a[^>]+rel="nofollow"[^>]+href="([^"]+)"[^>]*class="result-link"[^>]*>([\s\S]*?)<\/a>/gi,
        /href="([^"]+)"[^>]*class="[^"]*result__url[^"]*"[^>]*>([\s\S]*?)<\/a>/gi,
      ];

      for (const regex of linkRegexes) {
        let match: RegExpExecArray | null;
        while ((match = regex.exec(htmlText)) !== null) {
          if (results.length >= 7) break;
          const rawUrl = match[1];
          const rawTitle = match[2];
          const cleanTitle = unescapeHtml(rawTitle.replace(/<[^>]+>/g, "")).trim();
          const cleanUrl = cleanDdgUrl(unescapeHtml(rawUrl).trim());

          if (cleanTitle && cleanUrl.startsWith("http") && !results.some((r) => r.url === cleanUrl)) {
            results.push({ title: cleanTitle, url: cleanUrl });
          }
        }
        if (results.length > 0) break;
      }

      if (results.length === 0) {
        // Generic fallback parser
        const genericRegex = /href="(https?:\/\/(?!lite\.duckduckgo|html\.duckduckgo)[^"]+)"[^>]*>(?:<[^>]+>)*([^<]{4,120})/gi;
        let genMatch: RegExpExecArray | null;
        while ((genMatch = genericRegex.exec(htmlText)) !== null) {
          if (results.length >= 7) break;
          const url = genMatch[1];
          const title = unescapeHtml(genMatch[2].replace(/<[^>]+>/g, "")).trim();
          if (title && !results.some((r) => r.url === url)) {
            results.push({ title, url });
          }
        }
      }

      if (results.length === 0) {
        return { success: false, error: "چیزی پیدا نشد." };
      }

      const lines = results.map((r) => `• [${r.title}](${r.url})`);

      return {
        success: true,
        data: {
          query,
          results,
          formatted: lines.join("\n"),
        },
      };
    } catch (err) {
      return {
        success: false,
        error: `Search failed: ${err instanceof Error ? err.message : String(err)}`,
      };
    }
  }

  private async fetchWithTimeout(url: string): Promise<Response> {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), this.timeoutMs);
    try {
      return await this.fetchFn(url, {
        headers: {
          "User-Agent":
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        },
        signal: controller.signal,
      });
    } finally {
      clearTimeout(timeoutId);
    }
  }
}
