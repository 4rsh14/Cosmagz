import { ToolDefinition } from "../types";

export interface ToolExecutionContext {
  userId?: number;
  chatId?: number;
  env?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface ToolResult {
  success: boolean;
  data?: unknown;
  error?: string;
}

export interface AITool {
  readonly name: string;
  readonly description: string;
  readonly parameters: ToolDefinition["parameters"];
  execute(args: Record<string, unknown>, context?: ToolExecutionContext): Promise<ToolResult>;
}

export class ToolRegistry {
  private readonly tools = new Map<string, AITool>();

  register(tool: AITool): void {
    if (!tool.name || typeof tool.name !== "string") {
      throw new Error("Tool must provide a valid non-empty string name");
    }
    if (this.tools.has(tool.name)) {
      throw new Error(`Tool with name '${tool.name}' is already registered`);
    }
    this.tools.set(tool.name, tool);
  }

  get(name: string): AITool | undefined {
    return this.tools.get(name);
  }

  has(name: string): boolean {
    return this.tools.has(name);
  }

  list(): AITool[] {
    return Array.from(this.tools.values());
  }

  listDefinitions(): ToolDefinition[] {
    return Array.from(this.tools.values()).map((t) => ({
      name: t.name,
      description: t.description,
      parameters: t.parameters,
    }));
  }

  async execute(
    name: string,
    rawArgs: unknown,
    context?: ToolExecutionContext
  ): Promise<ToolResult> {
    const tool = this.tools.get(name);
    if (!tool) {
      return {
        success: false,
        error: `Unknown tool: '${name}' is not registered`,
      };
    }

    if (typeof rawArgs !== "object" || rawArgs === null || Array.isArray(rawArgs)) {
      return {
        success: false,
        error: `Invalid arguments for tool '${name}': expected a JSON object`,
      };
    }

    const args = rawArgs as Record<string, unknown>;

    // Validate required parameters defined by schema
    if (Array.isArray(tool.parameters.required)) {
      for (const requiredKey of tool.parameters.required) {
        if (!(requiredKey in args) || args[requiredKey] === undefined) {
          return {
            success: false,
            error: `Missing required parameter '${requiredKey}' for tool '${name}'`,
          };
        }
      }
    }

    try {
      return await tool.execute(args, context);
    } catch (err) {
      return {
        success: false,
        error: `Tool execution failed: ${err instanceof Error ? err.message : String(err)}`,
      };
    }
  }
}
