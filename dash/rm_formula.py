"""Rainmeter formula evaluator (Calc measures and option values wrapped in parentheses)."""
from __future__ import annotations

import math
import random
import re

_TOKEN = re.compile(
    r"\s*(?:(0x[0-9a-fA-F]+|\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+)|([A-Za-z_][A-Za-z_0-9]*)|"
    r"(\|\||&&|==|!=|<>|<=|>=|<<|>>|[-+*/%^<>=!?:(),&|~]))"
)

FUNCS = {
    "abs": abs, "sqrt": lambda x: math.sqrt(x) if x >= 0 else 0.0, "sin": math.sin, "cos": math.cos,
    "tan": math.tan, "asin": lambda x: math.asin(max(-1, min(1, x))), "acos": lambda x: math.acos(max(-1, min(1, x))),
    "atan": math.atan, "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh,
    "exp": lambda x: math.exp(min(x, 700)), "ln": lambda x: math.log(x) if x > 0 else 0.0,
    "log": lambda x: math.log10(x) if x > 0 else 0.0, "round": lambda x: math.floor(x + 0.5),
    "trunc": math.trunc, "floor": math.floor, "ceil": math.ceil, "frac": lambda x: x - math.trunc(x),
    "sgn": lambda x: (x > 0) - (x < 0), "max": max, "min": min,
    "clamp": lambda x, lo, hi: max(lo, min(hi, x)), "pow": lambda a, b: a ** b,
    "random": lambda *a: random.random() * (a[0] if a else 1),
}


class FormulaError(ValueError):
    pass


class _Parser:
    def __init__(self, text: str) -> None:
        self.tokens: list[tuple[str, str]] = []
        pos = 0
        text = text.strip()
        while pos < len(text):
            m = _TOKEN.match(text, pos)
            if not m:
                raise FormulaError(f"bad token at {pos}: {text[pos:pos + 8]!r}")
            if m.group(1) is not None:
                self.tokens.append(("num", m.group(1)))
            elif m.group(2) is not None:
                self.tokens.append(("id", m.group(2)))
            else:
                self.tokens.append(("op", m.group(3)))
            pos = m.end()
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else ("end", "")

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def accept(self, *ops: str) -> str | None:
        kind, val = self.peek()
        if kind == "op" and val in ops:
            self.i += 1
            return val
        return None

    def parse(self) -> float:
        value = self.ternary()
        if self.peek()[0] != "end":
            raise FormulaError("trailing input")
        return value

    def ternary(self) -> float:
        cond = self.logic_or()
        if self.accept("?"):
            a = self.ternary()
            if not self.accept(":"):
                raise FormulaError("missing ':'")
            b = self.ternary()
            return a if cond else b
        return cond

    def logic_or(self) -> float:
        left = self.logic_and()
        while self.accept("||"):
            right = self.logic_and()
            left = 1.0 if (left or right) else 0.0
        return left

    def logic_and(self) -> float:
        left = self.compare()
        while self.accept("&&"):
            right = self.compare()
            left = 1.0 if (left and right) else 0.0
        return left

    def compare(self) -> float:
        left = self.additive()
        while True:
            op = self.accept("==", "=", "!=", "<>", "<=", ">=", "<", ">")
            if not op:
                return left
            right = self.additive()
            if op in ("==", "="):
                left = 1.0 if left == right else 0.0
            elif op in ("!=", "<>"):
                left = 1.0 if left != right else 0.0
            elif op == "<=":
                left = 1.0 if left <= right else 0.0
            elif op == ">=":
                left = 1.0 if left >= right else 0.0
            elif op == "<":
                left = 1.0 if left < right else 0.0
            else:
                left = 1.0 if left > right else 0.0

    def additive(self) -> float:
        left = self.term()
        while True:
            op = self.accept("+", "-")
            if not op:
                return left
            right = self.term()
            left = left + right if op == "+" else left - right

    def term(self) -> float:
        left = self.unary()
        while True:
            op = self.accept("*", "/", "%")
            if not op:
                return left
            right = self.unary()
            if op == "*":
                left *= right
            elif right == 0:
                left = 0.0
            elif op == "/":
                left /= right
            else:
                left = math.fmod(left, right)

    def unary(self) -> float:
        if self.accept("-"):
            return -self.unary()
        if self.accept("+"):
            return self.unary()
        if self.accept("!"):
            return 0.0 if self.unary() else 1.0
        return self.power()

    def power(self) -> float:
        base = self.primary()
        if self.accept("^"):
            exp = self.unary()
            try:
                return float(base ** exp) if not isinstance(base ** exp, complex) else 0.0
            except (OverflowError, ZeroDivisionError):
                return 0.0
        return base

    def primary(self) -> float:
        kind, val = self.take()
        if kind == "num":
            return float(int(val, 16)) if val.lower().startswith("0x") else float(val)
        if kind == "op" and val == "(":
            inner = self.ternary()
            if not self.accept(")"):
                raise FormulaError("missing ')'")
            return inner
        if kind == "id":
            name = val.lower()
            if self.accept("("):
                args: list[float] = []
                if not self.accept(")"):
                    while True:
                        args.append(self.ternary())
                        if self.accept(")"):
                            break
                        if not self.accept(","):
                            raise FormulaError("bad argument list")
                func = FUNCS.get(name)
                if func is None:
                    raise FormulaError(f"unknown function {val}")
                try:
                    return float(func(*args))
                except (ValueError, TypeError, OverflowError):
                    return 0.0
            if name == "pi":
                return math.pi
            raise FormulaError(f"unknown name {val}")
        raise FormulaError("unexpected token")


def evaluate(text: str) -> float:
    return _Parser(text).parse()


def try_evaluate(text: str, default: float = 0.0) -> float:
    try:
        return evaluate(text)
    except (FormulaError, ValueError, ZeroDivisionError, OverflowError, RecursionError):
        return default
