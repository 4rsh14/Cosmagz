import { LLMTransport } from "../proxy";
import { ChatMessage, GenerateOptions, GenerateResult, ToolCall } from "../types";
import { LLMProvider } from "./base";
import { MalformedResponseError } from "../errors";
import { estimateTokens } from "../../utils/text";

export class OpenAICompatibleProvider implements LLMProvider {
  public readonly name: string;

  constructor(
    providerName: string,
    private readonly defaultModel: string,
    private readonly transport: LLMTransport
  ) {
    this.name = providerName;
  }

  async generate(
    messages: ChatMessage[],
    options: GenerateOptions = {},
    apiKey: string
  ): Promise<GenerateResult> {
    const model = options.model || this.defaultModel;

    const formattedMessages = messages.map((m) => {
      // 1. Tool result message
      if (m.role === "tool") {
        return {
          role: "tool",
          content: m.content,
          tool_call_id: m.toolCallId || "call_unknown",
          name: m.name,
        };
      }

      // 2. Assistant message with tool calls
      if (m.role === "assistant" && m.toolCalls && m.toolCalls.length > 0) {
        return {
          role: "assistant",
          content: m.content || null,
          tool_calls: m.toolCalls.map((tc) => ({
            id: tc.id,
            type: "function",
            function: {
              name: tc.name,
              arguments: JSON.stringify(tc.arguments),
            },
          })),
        };
      }

      // 3. Multimodal image message
      if (m.imageBase64) {
        const mime = m.imageMimeType || "image/jpeg";
        return {
          role: m.role,
          content: [
            { type: "text", text: m.content },
            {
              type: "image_url",
              image_url: {
                url: `data:${mime};base64,${m.imageBase64}`,
              },
            },
          ],
        };
      }

      // 4. Regular text message
      return {
        role: m.role,
        content: m.content,
      };
    });

    const payload: Record<string, unknown> = {
      model,
      messages: formattedMessages,
    };

    if (typeof options.temperature === "number") {
      payload.temperature = options.temperature;
    }
    if (typeof options.maxTokens === "number") {
      payload.max_tokens = options.maxTokens;
    }

    if (options.tools && options.tools.length > 0) {
      payload.tools = options.tools.map((t) => ({
        type: "function",
        function: {
          name: t.name,
          description: t.description,
          parameters: t.parameters,
        },
      }));
    }

    const headers: Record<string, string> = {
      Authorization: `Bearer ${apiKey}`,
    };

    if (this.name === "openrouter") {
      headers["HTTP-Referer"] = "https://cosmagz.internal";
      headers["X-Title"] = "cosmagz-bot";
    }

    const res = await this.transport.post("/chat/completions", {
      headers,
      body: JSON.stringify(payload),
      timeoutMs: options.timeoutMs,
    });

    let data: any;
    try {
      data = JSON.parse(res.bodyText);
    } catch (err) {
      throw new MalformedResponseError(
        `Failed to parse JSON response from ${this.name}: ${res.bodyText.slice(0, 300)}`,
        err
      );
    }

    if (!data || !Array.isArray(data.choices) || data.choices.length === 0) {
      throw new MalformedResponseError(
        `Response from ${this.name} missing 'choices' array: ${JSON.stringify(data).slice(0, 300)}`
      );
    }

    const firstChoice = data.choices[0];
    const message = firstChoice.message || {};
    const content = message.content || "";

    // Parse model-generated tool calls if present
    let toolCalls: ToolCall[] | undefined;
    if (Array.isArray(message.tool_calls) && message.tool_calls.length > 0) {
      toolCalls = message.tool_calls.map((tc: any) => {
        let args: Record<string, unknown> = {};
        if (typeof tc.function?.arguments === "string") {
          try {
            args = JSON.parse(tc.function.arguments);
          } catch {
            args = {};
          }
        } else if (typeof tc.function?.arguments === "object" && tc.function.arguments !== null) {
          args = tc.function.arguments;
        }

        return {
          id: tc.id || `call_${Math.random().toString(36).slice(2, 9)}`,
          name: tc.function?.name || "unknown",
          arguments: args,
        };
      });
    }

    // Normalized token usage accounting
    const usageObj = data.usage || {};
    const promptTokens =
      typeof usageObj.prompt_tokens === "number"
        ? usageObj.prompt_tokens
        : sumTokens(messages);
    const completionTokens =
      typeof usageObj.completion_tokens === "number"
        ? usageObj.completion_tokens
        : estimateTokens(content);
    const totalTokens =
      typeof usageObj.total_tokens === "number"
        ? usageObj.total_tokens
        : promptTokens + completionTokens;

    return {
      content,
      toolCalls,
      usage: {
        tokensIn: promptTokens,
        tokensOut: completionTokens,
        totalTokens,
      },
      model: data.model || model,
      provider: this.name,
      rawResponse: data,
    };
  }
}

function sumTokens(messages: ChatMessage[]): number {
  return messages.reduce((acc, m) => acc + estimateTokens(m.content), 0);
}
