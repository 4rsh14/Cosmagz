import { AITool, ToolExecutionContext, ToolResult } from "./registry";

const CONSTANTS: Record<string, number> = {
  pi: Math.PI,
  e: Math.E,
};

const FUNCTIONS: Record<string, (...args: number[]) => number> = {
  sqrt: Math.sqrt,
  log: Math.log,
  log10: Math.log10,
  sin: Math.sin,
  cos: Math.cos,
  tan: Math.tan,
};

const MAX_POWER = 10_000;

type TokenType = "NUMBER" | "IDENT" | "OP" | "LPAREN" | "RPAREN" | "COMMA" | "EOF";

interface Token {
  type: TokenType;
  value: string;
  num?: number;
}

function tokenize(input: string): Token[] {
  const tokens: Token[] = [];
  let i = 0;

  while (i < input.length) {
    const ch = input[i];

    if (/\s/.test(ch)) {
      i++;
      continue;
    }

    if (/[0-9]/.test(ch) || (ch === "." && /[0-9]/.test(input[i + 1] || ""))) {
      let numStr = "";
      while (i < input.length && (/[0-9.]/.test(input[i]) || (input[i].toLowerCase() === "e" && /[0-9+-]/.test(input[i + 1] || "")))) {
        numStr += input[i];
        if (input[i].toLowerCase() === "e" && (input[i + 1] === "+" || input[i + 1] === "-")) {
          i++;
          numStr += input[i];
        }
        i++;
      }
      const val = parseFloat(numStr);
      if (isNaN(val)) {
        throw new Error(`عدد نامعتبر: ${numStr}`);
      }
      tokens.push({ type: "NUMBER", value: numStr, num: val });
      continue;
    }

    if (/[a-zA-Z_]/.test(ch)) {
      let ident = "";
      while (i < input.length && /[a-zA-Z0-9_]/.test(input[i])) {
        ident += input[i];
        i++;
      }
      tokens.push({ type: "IDENT", value: ident.toLowerCase() });
      continue;
    }

    if (ch === "(") {
      tokens.push({ type: "LPAREN", value: "(" });
      i++;
      continue;
    }
    if (ch === ")") {
      tokens.push({ type: "RPAREN", value: ")" });
      i++;
      continue;
    }
    if (ch === ",") {
      tokens.push({ type: "COMMA", value: "," });
      i++;
      continue;
    }

    if (ch === "*" && input[i + 1] === "*") {
      tokens.push({ type: "OP", value: "**" });
      i += 2;
      continue;
    }

    if (ch === "/" && input[i + 1] === "/") {
      tokens.push({ type: "OP", value: "//" });
      i += 2;
      continue;
    }

    if ("+-*/%^".includes(ch)) {
      tokens.push({ type: "OP", value: ch === "^" ? "**" : ch });
      i++;
      continue;
    }

    throw new Error(`کاراکتر غیرمجاز: ${ch}`);
  }

  tokens.push({ type: "EOF", value: "" });
  return tokens;
}

class Parser {
  private pos = 0;
  private readonly tokens: Token[];

  constructor(tokens: Token[]) {
    this.tokens = tokens;
  }

  private peek(): Token {
    return this.tokens[this.pos];
  }

  private consume(): Token {
    return this.tokens[this.pos++];
  }

  parse(): number {
    const val = this.parseExpression();
    if (this.peek().type !== "EOF") {
      throw new Error(`کاراکترهای اضافه پس از عبارت: ${this.peek().value}`);
    }
    return val;
  }

  private parseExpression(): number {
    return this.parseAddSub();
  }

  private parseAddSub(): number {
    let left = this.parseMulDiv();

    while (this.peek().type === "OP" && (this.peek().value === "+" || this.peek().value === "-")) {
      const op = this.consume().value;
      const right = this.parseMulDiv();
      if (op === "+") left += right;
      else left -= right;
    }

    return left;
  }

  private parseMulDiv(): number {
    let left = this.parsePower();

    while (
      this.peek().type === "OP" &&
      (this.peek().value === "*" ||
        this.peek().value === "/" ||
        this.peek().value === "%" ||
        this.peek().value === "//")
    ) {
      const op = this.consume().value;
      const right = this.parsePower();

      if (op === "*") {
        left *= right;
      } else if (op === "/") {
        if (right === 0) throw new Error("تقسیم بر صفر");
        left /= right;
      } else if (op === "%") {
        if (right === 0) throw new Error("تقسیم بر صفر");
        left %= right;
      } else if (op === "//") {
        if (right === 0) throw new Error("تقسیم بر صفر");
        left = Math.floor(left / right);
      }
    }

    return left;
  }

  private parsePower(): number {
    const base = this.parseUnary();

    if (this.peek().type === "OP" && this.peek().value === "**") {
      this.consume();
      const exp = this.parsePower(); // right-associative

      if (Math.abs(exp) > MAX_POWER || (Math.abs(base) > 1000 && exp > 100)) {
        throw new Error("توان بیش از حد مجاز است");
      }

      return Math.pow(base, exp);
    }

    return base;
  }

  private parseUnary(): number {
    if (this.peek().type === "OP" && (this.peek().value === "+" || this.peek().value === "-")) {
      const op = this.consume().value;
      const val = this.parseUnary();
      return op === "-" ? -val : val;
    }

    return this.parsePrimary();
  }

  private parsePrimary(): number {
    const tok = this.peek();

    if (tok.type === "NUMBER") {
      this.consume();
      return tok.num!;
    }

    if (tok.type === "IDENT") {
      this.consume();
      const name = tok.value;

      if (this.peek().type === "LPAREN") {
        this.consume();
        const args: number[] = [];
        if (this.peek().type !== "RPAREN") {
          args.push(this.parseExpression());
          while (this.peek().type === "COMMA") {
            this.consume();
            args.push(this.parseExpression());
          }
        }
        if (this.peek().type !== "RPAREN") {
          throw new Error("پرانتز بسته نشده در فراخوانی تابع");
        }
        this.consume();

        if (!(name in FUNCTIONS)) {
          throw new Error(`تابع غیرمجاز: ${name}`);
        }
        return FUNCTIONS[name](...args);
      }

      if (name in CONSTANTS) {
        return CONSTANTS[name];
      }

      throw new Error(`متغیر یا شناسه غیرمجاز: ${name}`);
    }

    if (tok.type === "LPAREN") {
      this.consume();
      const val = this.parseExpression();
      if (this.peek().type !== "RPAREN") {
        throw new Error("پرانتز بسته نشده");
      }
      this.consume();
      return val;
    }

    throw new Error(`کاراکتر غیرمنتظره: ${tok.value || "پایان عبارت"}`);
  }
}

export function safeCalculate(expression: string): number {
  const trimmed = expression.trim();
  if (!trimmed) {
    throw new Error("عبارت ریاضی نمی‌تواند خالی باشد");
  }
  const tokens = tokenize(trimmed);
  const parser = new Parser(tokens);
  const result = parser.parse();
  if (!Number.isFinite(result)) {
    throw new Error("نتیجه محاسبه خارج از محدوده اعداد معتبر است");
  }
  return result;
}

export class CalculatorTool implements AITool {
  readonly name = "calculator";
  readonly description =
    "Evaluate mathematical expressions safely. Supports: +, -, *, /, **, %, //, " +
    "sqrt, log, log10, sin, cos, tan, pi, e. Use when user asks to calculate something.";

  readonly parameters = {
    type: "object" as const,
    properties: {
      expression: {
        type: "string",
        description: "Mathematical expression to evaluate (e.g. '(2+3)*sqrt(16)')",
      },
    },
    required: ["expression"],
  };

  async execute(
    args: Record<string, unknown>,
    _context?: ToolExecutionContext
  ): Promise<ToolResult> {
    const expr = typeof args.expression === "string" ? args.expression.trim() : "";
    if (!expr) {
      return {
        success: false,
        error: "Expression parameter is required.",
      };
    }

    try {
      const val = safeCalculate(expr);
      const formatted = Number.isInteger(val) ? val.toString() : val.toFixed(4).replace(/\.?0+$/, "");
      return {
        success: true,
        data: {
          expression: expr,
          result: val,
          formatted: `\`${expr}\` = \`${formatted}\``,
        },
      };
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      return {
        success: false,
        error: `خطای محاسبه: ${msg}`,
      };
    }
  }
}
