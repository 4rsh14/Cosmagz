import { AIConfig } from "../config";
import { LLMTransport } from "../proxy";
import { LLMProvider } from "./base";
import { OpenAICompatibleProvider } from "./openai_compatible";

export type { LLMProvider };
export { OpenAICompatibleProvider };

export function createProvider(config: AIConfig, transport: LLMTransport): LLMProvider {
  switch (config.provider.toLowerCase()) {
    case "openrouter":
    case "openai":
    case "custom":
    default:
      return new OpenAICompatibleProvider(config.provider, config.model, transport);
  }
}
