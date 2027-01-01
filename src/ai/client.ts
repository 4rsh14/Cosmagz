import { AIConfig, loadAIConfig } from "./config";
import {
  AuthenticationError,
  RateLimitError,
  TimeoutError,
  UpstreamFailureError,
} from "./errors";
import { KeyPool } from "./key_pool";
import { createProvider, LLMProvider } from "./providers";
import { LLMTransport } from "./proxy";
import { ChatMessage, GenerateOptions, GenerateResult } from "./types";

export class AIClient {
  private readonly config: AIConfig;
  private readonly keyPool: KeyPool;
  private readonly transport: LLMTransport;
  private readonly provider: LLMProvider;

  constructor(
    config: AIConfig,
    keyPool?: KeyPool,
    transport?: LLMTransport,
    provider?: LLMProvider
  ) {
    this.config = config;
    this.keyPool =
      keyPool ??
      new KeyPool(config.apiKeys, {
        defaultCooldownMs: config.keyCooldownMs,
      });
    this.transport = transport ?? new LLMTransport(config);
    this.provider = provider ?? createProvider(config, this.transport);
  }

  static fromEnv(env: Record<string, unknown>): AIClient {
    const config = loadAIConfig(env);
    return new AIClient(config);
  }

  getConfig(): AIConfig {
    return this.config;
  }

  getKeyPool(): KeyPool {
    return this.keyPool;
  }

  getTransport(): LLMTransport {
    return this.transport;
  }

  getProvider(): LLMProvider {
    return this.provider;
  }

  async generate(
    messages: ChatMessage[],
    options: GenerateOptions = {}
  ): Promise<GenerateResult> {
    const maxAttempts = Math.max(1, this.config.maxRetries + 1);
    let lastError: Error | undefined;

    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      let keyInfo: { key: string; index: number; masked: string };
      try {
        keyInfo = this.keyPool.getKey();
      } catch (err) {
        throw err;
      }

      try {
        const result = await this.provider.generate(messages, options, keyInfo.key);
        this.keyPool.markSuccess(keyInfo.key);
        return result;
      } catch (err) {
        lastError = err instanceof Error ? err : new Error(String(err));

        if (err instanceof RateLimitError) {
          this.keyPool.markRateLimited(keyInfo.key, err.retryAfterMs);
          if (attempt < maxAttempts && this.keyPool.hasAvailableKey()) {
            continue;
          }
          throw err;
        }

        if (err instanceof AuthenticationError) {
          this.keyPool.markInvalid(keyInfo.key);
          if (attempt < maxAttempts && this.keyPool.hasAvailableKey()) {
            continue;
          }
          throw err;
        }

        if (err instanceof UpstreamFailureError || err instanceof TimeoutError) {
          this.keyPool.markTemporaryFailure(keyInfo.key);
          if (attempt < maxAttempts && this.keyPool.hasAvailableKey()) {
            continue;
          }
          throw err;
        }

        // Non-retryable: InvalidRequestError, InvalidModelError, ProxyError, MalformedResponseError
        throw err;
      }
    }

    throw lastError || new Error("Failed to complete LLM request after retries");
  }
}
