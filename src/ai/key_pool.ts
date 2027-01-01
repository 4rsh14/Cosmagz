import { AllKeysExhaustedError } from "./errors";

export interface KeyState {
  key: string;
  isDisabled: boolean;
  cooldownUntil: number;
  failureCount: number;
  successCount: number;
}

export interface KeyPoolOptions {
  defaultCooldownMs?: number;
  tempFailureCooldownMs?: number;
}

export function maskKey(key: string): string {
  if (!key) return "[empty]";
  const trimmed = key.trim();
  if (trimmed.length <= 8) return "***";
  return `...${trimmed.slice(-4)}`;
}

export class KeyPool {
  private readonly states: KeyState[];
  private currentIndex = 0;
  private readonly defaultCooldownMs: number;
  private readonly tempFailureCooldownMs: number;

  constructor(
    keys: string | string[],
    options: KeyPoolOptions = {}
  ) {
    const rawList = Array.isArray(keys) ? keys : keys.split(",");
    const sanitized = rawList
      .map((k) => k.trim())
      .filter((k) => k.length > 0);

    if (sanitized.length === 0) {
      throw new Error("KeyPool requires at least one non-empty API key");
    }

    this.states = sanitized.map((key) => ({
      key,
      isDisabled: false,
      cooldownUntil: 0,
      failureCount: 0,
      successCount: 0,
    }));

    this.defaultCooldownMs = options.defaultCooldownMs ?? 60_000;
    this.tempFailureCooldownMs = options.tempFailureCooldownMs ?? 5_000;
  }

  get size(): number {
    return this.states.length;
  }

  get availableCount(): number {
    const now = Date.now();
    return this.states.filter((s) => !s.isDisabled && now >= s.cooldownUntil).length;
  }

  hasAvailableKey(): boolean {
    return this.availableCount > 0;
  }

  getKey(): { key: string; index: number; masked: string } {
    const now = Date.now();
    const count = this.states.length;

    for (let i = 0; i < count; i++) {
      const idx = (this.currentIndex + i) % count;
      const state = this.states[idx];

      if (!state.isDisabled && now >= state.cooldownUntil) {
        this.currentIndex = (idx + 1) % count;
        return { key: state.key, index: idx, masked: maskKey(state.key) };
      }
    }

    const availableCooldowns = this.states
      .filter((s) => !s.isDisabled && s.cooldownUntil > now)
      .map((s) => s.cooldownUntil - now);

    const minRetryAfter =
      availableCooldowns.length > 0 ? Math.min(...availableCooldowns) : undefined;

    throw new AllKeysExhaustedError(
      `All ${count} API keys are exhausted, disabled, or in cooldown`,
      minRetryAfter
    );
  }

  markSuccess(key: string): void {
    const state = this.states.find((s) => s.key === key);
    if (state) {
      state.failureCount = 0;
      state.successCount++;
    }
  }

  markRateLimited(key: string, retryAfterMs?: number): void {
    const state = this.states.find((s) => s.key === key);
    if (state) {
      state.failureCount++;
      const cooldown = retryAfterMs && retryAfterMs > 0 ? retryAfterMs : this.defaultCooldownMs;
      state.cooldownUntil = Date.now() + cooldown;
    }
  }

  markTemporaryFailure(key: string, cooldownMs?: number): void {
    const state = this.states.find((s) => s.key === key);
    if (state) {
      state.failureCount++;
      const cooldown = cooldownMs ?? this.tempFailureCooldownMs;
      state.cooldownUntil = Date.now() + cooldown;
    }
  }

  markInvalid(key: string): void {
    const state = this.states.find((s) => s.key === key);
    if (state) {
      state.isDisabled = true;
      state.failureCount++;
    }
  }

  reset(): void {
    for (const state of this.states) {
      state.isDisabled = false;
      state.cooldownUntil = 0;
      state.failureCount = 0;
    }
    this.currentIndex = 0;
  }
}
