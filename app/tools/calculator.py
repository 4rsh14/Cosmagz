"""Safe calculator tool using AST evaluation (no eval)."""

from __future__ import annotations

import ast
import math
import operator
from typing import Any

from app.tools.base import Tool, ToolResult, ToolSchema

_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
    ast.FloorDiv: operator.floordiv,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}

_FUNCS = {
    "sqrt": math.sqrt,
    "log": math.log,
    "log10": math.log10,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "pi": math.pi,
    "e": math.e,
}

_MAX_POWER = 10_000


def _safe_eval(node: ast.AST) -> Any:
    match node:
        case ast.Expression(body=body):
            return _safe_eval(body)
        case ast.Constant(value=val) if isinstance(val, (int, float)):
            return val
        case ast.BinOp(left=left_node, op=op, right=right_node) if type(op) in _OPS:
            left = _safe_eval(left_node)
            right = _safe_eval(right_node)
            if isinstance(op, ast.Pow):
                if abs(right) > _MAX_POWER or (abs(left) > 1000 and right > 100):
                    raise ValueError("توان بیش از حد مجاز است")
            return _OPS[type(op)](left, right)
        case ast.UnaryOp(op=op, operand=operand) if type(op) in _OPS:
            return _OPS[type(op)](_safe_eval(operand))
        case ast.Name(id=name_id) if name_id in _FUNCS:
            return _FUNCS[name_id]
        case ast.Call(func=ast.Name(id=func_id), args=args) if func_id in _FUNCS:
            func = _FUNCS[func_id]
            if callable(func):
                return func(*[_safe_eval(a) for a in args])
            raise ValueError(f"{func_id} تابع معتبر نیست")
        case _:
            raise ValueError("عبارت شامل عملگر یا تابع غیرمجاز است")



class CalculatorTool(Tool):
    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="calculator",
            description=(
                "Evaluate mathematical expressions safely. Supports: +, -, *, /, **, %, //, "
                "sqrt, log, log10, sin, cos, tan, pi, e. Use when user asks to calculate something."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "Mathematical expression to evaluate (e.g. '(2+3)*sqrt(16)')",
                    },
                },
                "required": ["expression"],
            },
        )

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
    ) -> ToolResult:
        expr = arguments.get("expression", "").strip()
        if not expr:
            return ToolResult(success=False, content="Expression parameter is required.")

        try:
            tree = ast.parse(expr, mode="eval")
            value = _safe_eval(tree)
            formatted = f"{value:g}" if isinstance(value, float) else str(value)
            return ToolResult(success=True, content=f"`{expr}` = `{formatted}`")
        except ZeroDivisionError:
            return ToolResult(success=False, content="خطای محاسبه: تقسیم بر صفر")
        except Exception as exc:
            return ToolResult(success=False, content=f"خطا: {exc}")
