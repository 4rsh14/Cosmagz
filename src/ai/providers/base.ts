import { ChatMessage, GenerateOptions, GenerateResult } from "../types";

export interface LLMProvider {
  readonly name: string;
  generate(
    messages: ChatMessage[],
    options: GenerateOptions,
    apiKey: string
  ): Promise<GenerateResult>;
}
