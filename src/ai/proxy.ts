import { AIConfig } from "./config";
import {
  AuthenticationError,
  InvalidModelError,
  InvalidRequestError,
  ProxyError,
  RateLimitError,
  TimeoutError,
  UpstreamFailureError,
} from "./errors";
import { TransportResponse } from "./types";

export interface ResolvedEndpoint {
  url: string;
  isProxy: boolean;
}

export function resolveLLMEndpoint(path: string, config: AIConfig): ResolvedEndpoint {
  const cleanPath = path.startsWith("/") ? path : `/${path}`;

  if (config.proxyEnabled) {
    if (!config.proxyUrl) {
      throw new ProxyError("LLM_PROXY_ENABLED is true, but LLM_PROXY_URL is not configured");
    }
    return {
      url: `${config.proxyUrl}${cleanPath}`,
      isProxy: true,
    };
  }

  return {
    url: `${config.baseUrl}${cleanPath}`,
    isProxy: false,
  };
}

export function parseRetryAfterMs(headerVal: string | null): number | undefined {
  if (!headerVal) return undefined;
  const seconds = parseFloat(headerVal);
  if (!isNaN(seconds) && seconds > 0) {
    return Math.round(seconds * 1000);
  }
  const dateMs = Date.parse(headerVal);
  if (!isNaN(dateMs)) {
    const diff = dateMs - Date.now();
    return diff > 0 ? diff : undefined;
  }
  return undefined;
}

export interface TransportRequestOptions {
  headers?: Record<string, string>;
  body: string;
  timeoutMs?: number;
  fetchFn?: typeof fetch;
}

export class LLMTransport {
  private readonly defaultFetch: typeof fetch;

  constructor(
    private readonly config: AIConfig,
    options: { fetchFn?: typeof fetch } = {}
  ) {
    this.defaultFetch = options.fetchFn ?? fetch;
  }

  async post(path: string, options: TransportRequestOptions): Promise<TransportResponse> {
    const { url, isProxy } = resolveLLMEndpoint(path, this.config);
    const timeoutMs = options.timeoutMs ?? this.config.timeoutMs;
    const fetchImpl = options.fetchFn ?? this.defaultFetch;

    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      ...options.headers,
    };

    if (isProxy && this.config.proxyApiKey) {
      headers["X-Proxy-Key"] = this.config.proxyApiKey;
    }

    const controller = new AbortController();
    let timeoutId: ReturnType<typeof setTimeout> | undefined;

    const timeoutPromise = new Promise<never>((_, reject) => {
      timeoutId = setTimeout(() => {
        controller.abort();
        reject(
          new TimeoutError(
            `Request to ${isProxy ? "proxy" : "LLM provider"} timed out after ${timeoutMs}ms`
          )
        );
      }, timeoutMs);
    });

    let res: Response;
    try {
      res = await Promise.race([
        fetchImpl(url, {
          method: "POST",
          headers,
          body: options.body,
          signal: controller.signal,
        }),
        timeoutPromise,
      ]);
    } catch (err) {
      if (err instanceof TimeoutError) {
        throw err;
      }
      if (err instanceof Error && err.name === "AbortError") {
        throw new TimeoutError(`Request timed out after ${timeoutMs}ms`, err);
      }
      if (isProxy) {
        throw new ProxyError(
          `Failed to connect to LLM proxy: ${err instanceof Error ? err.message : String(err)}`,
          undefined,
          err
        );
      }
      throw new UpstreamFailureError(
        `Failed to reach LLM provider: ${err instanceof Error ? err.message : String(err)}`,
        500,
        err
      );
    } finally {
      if (timeoutId) clearTimeout(timeoutId);
    }

    const bodyText = await res.text();

    if (res.status >= 200 && res.status < 300) {
      return {
        status: res.status,
        headers: res.headers,
        bodyText,
        isProxy,
      };
    }

    // Proxy-specific failure status codes
    if (isProxy && (res.status === 502 || res.status === 504 || res.status === 407)) {
      throw new ProxyError(
        `Proxy returned error (${res.status}): ${bodyText.slice(0, 500)}`,
        res.status
      );
    }

    // Auth failures
    if (res.status === 401 || res.status === 403) {
      throw new AuthenticationError(
        `LLM upstream auth failure (${res.status}): ${bodyText.slice(0, 500)}`
      );
    }

    // Rate limits
    if (res.status === 429) {
      const retryAfterMs = parseRetryAfterMs(res.headers.get("retry-after"));
      throw new RateLimitError(
        `LLM rate limit reached (429): ${bodyText.slice(0, 500)}`,
        retryAfterMs
      );
    }

    // Model not found
    if (res.status === 404 && bodyText.toLowerCase().includes("model")) {
      throw new InvalidModelError(`Model not found (404): ${bodyText.slice(0, 500)}`);
    }

    // Upstream server errors
    if (res.status >= 500) {
      throw new UpstreamFailureError(
        `LLM upstream error (${res.status}): ${bodyText.slice(0, 500)}`,
        res.status
      );
    }

    // General client bad requests
    throw new InvalidRequestError(
      `LLM client error (${res.status}): ${bodyText.slice(0, 500)}`
    );
  }
}
