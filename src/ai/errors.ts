export class AIError extends Error {
  constructor(message: string, public readonly cause?: unknown) {
    super(message);
    this.name = this.constructor.name;
    Object.setPrototypeOf(this, new.target.prototype);
  }
}

export class AuthenticationError extends AIError {
  constructor(message = "Authentication failed: invalid or unauthorized API key", cause?: unknown) {
    super(message, cause);
  }
}

export class RateLimitError extends AIError {
  constructor(
    message = "Rate limit exceeded (429)",
    public readonly retryAfterMs?: number,
    cause?: unknown
  ) {
    super(message, cause);
  }
}

export class TimeoutError extends AIError {
  constructor(message = "LLM request timed out", cause?: unknown) {
    super(message, cause);
  }
}

export class UpstreamFailureError extends AIError {
  constructor(
    message = "Upstream provider error (5xx)",
    public readonly statusCode = 500,
    cause?: unknown
  ) {
    super(message, cause);
  }
}

export class InvalidRequestError extends AIError {
  constructor(message = "Invalid request payload (400)", cause?: unknown) {
    super(message, cause);
  }
}

export class InvalidModelError extends AIError {
  constructor(message = "Specified model not found or unsupported", cause?: unknown) {
    super(message, cause);
  }
}

export class ProxyError extends AIError {
  constructor(
    message = "Proxy error encountered while routing LLM request",
    public readonly statusCode?: number,
    cause?: unknown
  ) {
    super(message, cause);
  }
}

export class MalformedResponseError extends AIError {
  constructor(message = "Malformed or unexpected response from LLM provider", cause?: unknown) {
    super(message, cause);
  }
}

export class AllKeysExhaustedError extends AIError {
  constructor(
    message = "All LLM API keys in the pool are exhausted, rate-limited, or disabled",
    public readonly retryAfterMs?: number,
    cause?: unknown
  ) {
    super(message, cause);
  }
}

export class ToolExecutionError extends AIError {
  constructor(
    message: string,
    public readonly toolName: string,
    cause?: unknown
  ) {
    super(message, cause);
  }
}
