import { AITool, ToolExecutionContext, ToolResult } from "./registry";

const ALLOWED_SCHEMES = new Set(["http:", "https:"]);
const MAX_RESPONSE_BYTES = 1_000_000;
const MAX_REDIRECTS = 5;

function parseIpv4ToNumber(ipStr: string): number | null {
  const parts = ipStr.split(".");
  if (parts.length !== 4) return null;

  let num = 0;
  for (let i = 0; i < 4; i++) {
    const part = parts[i];
    if (!/^\d+$/.test(part)) return null;
    const n = parseInt(part, 10);
    if (n < 0 || n > 255) return null;
    num = (num << 8) | n;
  }
  return num >>> 0;
}

export function isPrivateOrRestrictedHost(hostname: string): boolean {
  const host = hostname.toLowerCase().trim().replace(/^\[|\]$/g, "");

  // 1. Specific prohibited hostnames
  if (
    host === "localhost" ||
    host.endsWith(".localhost") ||
    host.endsWith(".local") ||
    host.endsWith(".internal") ||
    host.endsWith(".corp") ||
    host === "instance-data" ||
    host === "metadata.google.internal"
  ) {
    return true;
  }

  // 2. Direct IPv4 check (dotted decimal or numeric integer)
  let ipNum = parseIpv4ToNumber(host);

  // Check decimal integer / hex IP representations (e.g. 2130706433 or 0x7f000001)
  if (ipNum === null) {
    if (/^0x[0-9a-f]+$/i.test(host)) {
      const parsed = parseInt(host, 16);
      if (parsed >= 0 && parsed <= 0xffffffff) ipNum = parsed >>> 0;
    } else if (/^\d+$/.test(host)) {
      const parsed = parseInt(host, 10);
      if (parsed >= 0 && parsed <= 0xffffffff) ipNum = parsed >>> 0;
    }
  }

  if (ipNum !== null) {
    const b1 = (ipNum >>> 24) & 0xff;
    const b2 = (ipNum >>> 16) & 0xff;

    // 0.0.0.0/8 (Current network)
    if (b1 === 0) return true;
    // 10.0.0.0/8 (Private)
    if (b1 === 10) return true;
    // 127.0.0.0/8 (Loopback)
    if (b1 === 127) return true;
    // 169.254.0.0/16 (Link-local / Cloud metadata: 169.254.169.254)
    if (b1 === 169 && b2 === 254) return true;
    // 172.16.0.0/12 (Private: 172.16.0.0 - 172.31.255.255)
    if (b1 === 172 && b2 >= 16 && b2 <= 31) return true;
    // 192.168.0.0/16 (Private)
    if (b1 === 192 && b2 === 168) return true;
    // 100.64.0.0/10 (Carrier-grade NAT: 100.64.0.0 - 100.127.255.255)
    if (b1 === 100 && b2 >= 64 && b2 <= 127) return true;
    // 192.0.0.0/24 (IETF protocol)
    if (b1 === 192 && b2 === 0) return true;
    // 198.18.0.0/15 (Benchmark)
    if (b1 === 198 && (b2 === 18 || b2 === 19)) return true;
    // 224.0.0.0/4 (Multicast)
    if (b1 >= 224 && b1 <= 239) return true;
    // 240.0.0.0/4 (Reserved)
    if (b1 >= 240) return true;
  }

  // 3. IPv6 check
  if (
    host === "::1" ||
    host === "0:0:0:0:0:0:0:1" ||
    host === "::" ||
    host.startsWith("fe80:") || // Link-local
    host.startsWith("fe90:") ||
    host.startsWith("fea0:") ||
    host.startsWith("feb0:") ||
    host.startsWith("fc00:") || // Unique local
    host.startsWith("fd00:") ||
    host.startsWith("::ffff:127.") || // IPv4-mapped loopback
    host.startsWith("::ffff:10.") ||
    host.startsWith("::ffff:192.168.") ||
    host.startsWith("::ffff:169.254.")
  ) {
    return true;
  }

  return false;
}

export function validateUrlForSsrf(rawUrl: string): { valid: boolean; url?: URL; error?: string } {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return { valid: false, error: `Invalid URL format: '${rawUrl}'` };
  }

  if (!ALLOWED_SCHEMES.has(parsed.protocol.toLowerCase())) {
    return {
      valid: false,
      error: `Only HTTP/HTTPS URLs are allowed (got: '${parsed.protocol}').`,
    };
  }

  const hostname = parsed.hostname;
  if (!hostname) {
    return { valid: false, error: "Invalid URL: no hostname found." };
  }

  if (isPrivateOrRestrictedHost(hostname)) {
    return {
      valid: false,
      error: "Access to private or internal addresses is blocked for security.",
    };
  }

  return { valid: true, url: parsed };
}

export class WebFetchTool implements AITool {
  readonly name = "web_fetch";
  readonly description =
    "Fetch the text content of a public web page. Returns up to " +
    `${MAX_RESPONSE_BYTES / 1000}KB of text. Blocks private/internal URLs.`;

  readonly parameters = {
    type: "object" as const,
    properties: {
      url: {
        type: "string",
        description: "The HTTP(S) URL to fetch",
      },
    },
    required: ["url"],
  };

  private readonly fetchFn: typeof fetch;
  private readonly timeoutMs: number;
  private readonly maxBytes: number;

  constructor(
    options: {
      fetchFn?: typeof fetch;
      timeoutMs?: number;
      maxBytes?: number;
    } = {}
  ) {
    this.fetchFn = options.fetchFn ?? fetch;
    this.timeoutMs = options.timeoutMs ?? 15_000;
    this.maxBytes = options.maxBytes ?? MAX_RESPONSE_BYTES;
  }

  async execute(
    args: Record<string, unknown>,
    _context?: ToolExecutionContext
  ): Promise<ToolResult> {
    const rawUrl = typeof args.url === "string" ? args.url.trim() : "";
    if (!rawUrl) {
      return { success: false, error: "URL parameter is required." };
    }

    let currentUrl = rawUrl;
    let redirectCount = 0;

    while (redirectCount <= MAX_REDIRECTS) {
      // Validate SSRF on initial URL and every subsequent redirect
      const validation = validateUrlForSsrf(currentUrl);
      if (!validation.valid) {
        return { success: false, error: validation.error };
      }

      try {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), this.timeoutMs);
        let res: Response;
        try {
          res = await this.fetchFn(currentUrl, {
            method: "GET",
            headers: {
              "User-Agent":
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
              Accept:
                "text/html,application/xhtml+xml,application/xml,application/json;q=0.9,*/*;q=0.8",
            },
            redirect: "manual",
            signal: controller.signal,
          });
        } finally {
          clearTimeout(timeoutId);
        }

        // Check for redirects (301, 302, 303, 307, 308)
        if ([301, 302, 303, 307, 308].includes(res.status)) {
          const location = res.headers.get("Location") || res.headers.get("location");
          if (!location) {
            return {
              success: false,
              error: `Redirect header missing on HTTP ${res.status}`,
            };
          }

          currentUrl = new URL(location, currentUrl).toString();
          redirectCount++;
          if (redirectCount > MAX_REDIRECTS) {
            return { success: false, error: "Too many redirects (exceeded maximum of 5)." };
          }
          continue;
        }

        if (!res.ok) {
          return {
            success: false,
            error: `HTTP ${res.status}: ${res.statusText || "Fetch error"}`,
          };
        }

        const contentType = (res.headers.get("Content-Type") || res.headers.get("content-type") || "").toLowerCase();
        if (
          contentType &&
          !contentType.includes("text") &&
          !contentType.includes("json") &&
          !contentType.includes("xml") &&
          !contentType.includes("html")
        ) {
          return {
            success: false,
            error: `Non-text content type: '${contentType}'. Only text/html/json pages are supported.`,
          };
        }

        const rawText = await res.text();
        const truncated = rawText.length > this.maxBytes;
        const body = rawText.slice(0, this.maxBytes);
        const suffix = truncated ? "\n\n[… content truncated …]" : "";

        return {
          success: true,
          data: {
            url: currentUrl,
            statusCode: res.status,
            contentLength: rawText.length,
            truncated,
            content: body + suffix,
          },
        };
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") {
          return {
            success: false,
            error: `Request timed out after ${this.timeoutMs}ms`,
          };
        }
        return {
          success: false,
          error: `Fetch failed: ${err instanceof Error ? err.message : String(err)}`,
        };
      }
    }

    return { success: false, error: "Too many redirects." };
  }
}
