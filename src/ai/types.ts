export type Role = "system" | "user" | "assistant" | "tool";

export interface ToolCall {
  id: string;
  name: string;
  arguments: Record<string, unknown>;
}

export interface ChatMessage {
  role: Role;
  content: string;
  name?: string;
  toolCallId?: string;
  toolCalls?: ToolCall[];
  imageBase64?: string | null;
  imageMimeType?: string | null;
}

export interface ToolDefinition {
  name: string;
  description: string;
  parameters: {
    type: "object";
    properties: Record<string, unknown>;
    required?: string[];
    [key: string]: unknown;
  };
}

export interface NormalizedUsage {
  tokensIn: number;
  tokensOut: number;
  totalTokens: number;
}

export interface GenerateOptions {
  model?: string;
  temperature?: number;
  maxTokens?: number;
  tools?: ToolDefinition[];
  timeoutMs?: number;
}

export interface GenerateResult {
  content: string;
  toolCalls?: ToolCall[];
  usage: NormalizedUsage;
  model: string;
  provider: string;
  rawResponse?: unknown;
}

export interface LLMRequestPayload {
  url: string;
  headers: Record<string, string>;
  body: string;
  timeoutMs: number;
}

export interface TransportResponse {
  status: number;
  headers: Headers;
  bodyText: string;
  isProxy: boolean;
}
