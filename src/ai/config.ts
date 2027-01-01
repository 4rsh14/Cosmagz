export interface AIConfig {
  provider: string;
  baseUrl: string;
  model: string;
  apiKeys: string[];
  proxyEnabled: boolean;
  proxyUrl?: string;
  proxyApiKey?: string;
  timeoutMs: number;
  maxRetries: number;
  keyCooldownMs: number;
}

export function parseBoolean(value: unknown): boolean {
  if (typeof value === "boolean") return value;
  if (typeof value === "number") return value === 1;
  if (typeof value === "string") {
    const s = value.trim().toLowerCase();
    return s === "true" || s === "1" || s === "yes" || s === "on";
  }
  return false;
}

export function loadAIConfig(env: Record<string, unknown> = {}): AIConfig {
  const provider = (env.LLM_PROVIDER as string) || "openrouter";

  let defaultBaseUrl = "https://openrouter.ai/api/v1";
  if (provider === "openai") {
    defaultBaseUrl = "https://api.openai.com/v1";
  } else if (provider === "gemini") {
    defaultBaseUrl = "https://generativelanguage.googleapis.com/v1beta";
  }

  const baseUrl = ((env.LLM_BASE_URL as string) || defaultBaseUrl).replace(/\/+$/, "");
  const model =
    (env.LLM_MODEL as string) ||
    (env.DEFAULT_MODEL as string) ||
    "meta-llama/llama-3.3-70b-instruct";

  const rawKeys: string[] = [];
  if (env.LLM_API_KEYS && typeof env.LLM_API_KEYS === "string") {
    rawKeys.push(...env.LLM_API_KEYS.split(","));
  }
  if (env.LLM_API_KEY && typeof env.LLM_API_KEY === "string") {
    rawKeys.push(...env.LLM_API_KEY.split(","));
  }
  if (env.OPENROUTER_API_KEY && typeof env.OPENROUTER_API_KEY === "string") {
    rawKeys.push(...env.OPENROUTER_API_KEY.split(","));
  }
  if (env.OPENAI_API_KEY && typeof env.OPENAI_API_KEY === "string") {
    rawKeys.push(...env.OPENAI_API_KEY.split(","));
  }

  const apiKeys = Array.from(
    new Set(rawKeys.map((k) => k.trim()).filter((k) => k.length > 0))
  );

  const proxyEnabled = parseBoolean(env.LLM_PROXY_ENABLED);
  const proxyUrl = env.LLM_PROXY_URL
    ? (env.LLM_PROXY_URL as string).trim().replace(/\/+$/, "")
    : undefined;
  const proxyApiKey = env.LLM_PROXY_API_KEY
    ? (env.LLM_PROXY_API_KEY as string).trim()
    : undefined;

  const timeoutMs =
    typeof env.LLM_TIMEOUT_MS === "number"
      ? env.LLM_TIMEOUT_MS
      : typeof env.LLM_TIMEOUT_SECONDS === "number"
      ? env.LLM_TIMEOUT_SECONDS * 1000
      : 60_000;

  const maxRetries =
    typeof env.LLM_MAX_RETRIES === "number"
      ? env.LLM_MAX_RETRIES
      : parseInt((env.LLM_MAX_RETRIES as string) || "2", 10) || 2;

  const keyCooldownMs =
    typeof env.LLM_KEY_COOLDOWN_MS === "number"
      ? env.LLM_KEY_COOLDOWN_MS
      : typeof env.LLM_KEY_COOLDOWN_SECONDS === "number"
      ? env.LLM_KEY_COOLDOWN_SECONDS * 1000
      : 60_000;

  return {
    provider,
    baseUrl,
    model,
    apiKeys,
    proxyEnabled,
    proxyUrl,
    proxyApiKey,
    timeoutMs,
    maxRetries,
    keyCooldownMs,
  };
}
