export * from "./registry";
export * from "./calculator";
export * from "./weather";
export * from "./wiki";
export * from "./prices";
export * from "./search";
export * from "./web_fetch";

import { ToolRegistry } from "./registry";
import { CalculatorTool } from "./calculator";
import { WeatherTool } from "./weather";
import { WikiTool } from "./wiki";
import { CryptoPriceTool, IranPriceTool } from "./prices";
import { WebSearchTool } from "./search";
import { WebFetchTool } from "./web_fetch";

export interface DefaultToolOptions {
  fetchFn?: typeof fetch;
  timeoutMs?: number;
}

export function createDefaultToolRegistry(options: DefaultToolOptions = {}): ToolRegistry {
  const registry = new ToolRegistry();

  registry.register(new CalculatorTool());
  registry.register(new WeatherTool(options));
  registry.register(new WikiTool(options));
  registry.register(new CryptoPriceTool(options));
  registry.register(new IranPriceTool(options));
  registry.register(new WebSearchTool(options));
  registry.register(new WebFetchTool(options));

  return registry;
}
