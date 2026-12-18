"""A small, safe arithmetic evaluator for the agent ``calc`` tool.

No eval/exec: the expression is parsed with ``ast.parse(mode="eval")`` and walked over
a whitelist — numeric constants, bound variable names, + - * / // % **, unary +/-,
constant-index / constant-slice subscripts on list variables, and a fixed set of
functions. Everything else (attributes, comprehensions, lambdas, comparisons, strings,
keyword arguments, calls to anything not listed) is rejected. Size is bounded:
expression length, AST node count, list length, exponent size and result finiteness.

Numeric literals written in the expression are returned as ``constants`` so the caller
can record them as agent-given (``from="given"``); only the unit-conversion constants
in ``UNIT_CONSTANTS`` are not flagged.
"""

from __future__ import annotations

import ast
import math
import statistics
from collections.abc import Callable
from typing import Any, cast

MAX_EXPRESSION = 500
MAX_NODES = 200
MAX_LIST = 10_000
MAX_EXPONENT = 16
UNIT_CONSTANTS = frozenset({0, 1, 2, 100, 252, 365, 10_000})


class CalcError(ValueError):
    pass


def _seq(name: str, v: Any) -> list[float]:
    if not isinstance(v, list):
        raise CalcError(f"{name}() needs a list")
    if not v:
        raise CalcError(f"{name}() of an empty list")
    return v


def _len(x: Any) -> int:
    if not isinstance(x, list):
        raise CalcError("len() needs a list")
    return len(x)


def _stdev(x: Any) -> float:
    values = _seq("stdev", x)
    if len(values) < 2:
        raise CalcError("stdev() needs at least 2 values")
    return statistics.stdev(values)


def _extreme(fn: Any, name: str, *args: Any) -> float:
    return fn(_seq(name, args[0]) if len(args) == 1 else [_num(v) for v in args])


FUNCTIONS: dict[str, Any] = {
    "abs": lambda x: abs(_num(x)),
    "sqrt": lambda x: math.sqrt(_nonneg(_num(x))),
    "round": lambda x, n=0: round(_num(x), int(_num(n))),
    "len": _len,
    "sum": lambda x: math.fsum(_seq("sum", x)),
    "min": lambda *a: _extreme(min, "min", *a),
    "max": lambda *a: _extreme(max, "max", *a),
    "mean": lambda x: statistics.fmean(_seq("mean", x)),
    "median": lambda x: statistics.median(_seq("median", x)),
    "stdev": _stdev,
}

_BINOPS = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: lambda a, b: a % b,
}


def _num(v: Any) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise CalcError("expected a number, got a list" if isinstance(v, list) else f"expected a number, got {v!r}")
    return float(v)


def _nonneg(v: float) -> float:
    if v < 0:
        raise CalcError("sqrt() of a negative number")
    return v


def _const_int(node: ast.AST | None) -> int | None:
    if node is None:
        return None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _const_int(node.operand)
        return None if inner is None else -inner
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    raise CalcError("subscripts must be constant integers or slices of them")


class _Evaluator:
    """Walks a parsed expression; one method per allowed node type."""

    def __init__(self, variables: dict[str, Any]) -> None:
        self.variables = variables
        self._dispatch: dict[type, Callable[[Any], Any]] = {
            ast.Expression: lambda n: self.ev(n.body),
            ast.Constant: self._constant,
            ast.Name: self._name,
            ast.UnaryOp: self._unary,
            ast.BinOp: self._binop,
            ast.Subscript: self._subscript,
            ast.Call: self._call,
        }

    def ev(self, node: ast.AST) -> Any:
        handler = self._dispatch.get(type(node))
        if handler is None or (isinstance(node, ast.UnaryOp) and not isinstance(node.op, (ast.UAdd, ast.USub))):
            raise CalcError(f"{type(node).__name__} is not allowed")
        return handler(node)

    @staticmethod
    def _constant(node: ast.Constant) -> float:
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise CalcError("only numeric constants are allowed")
        try:
            return float(node.value)
        except OverflowError:
            raise CalcError("numeric constant too large") from None

    def _name(self, node: ast.Name) -> Any:
        if node.id not in self.variables:
            raise CalcError(f"unknown name {node.id!r} — bind it in variables")
        return self.variables[node.id]

    def _unary(self, node: ast.UnaryOp) -> float:
        v = _num(self.ev(node.operand))
        return -v if isinstance(node.op, ast.USub) else v

    def _binop(self, node: ast.BinOp) -> float:
        a, b = _num(self.ev(node.left)), _num(self.ev(node.right))
        if isinstance(node.op, ast.Pow):
            return _power(a, b)
        fn = _BINOPS.get(type(node.op))
        if fn is None:
            raise CalcError(f"operator {type(node.op).__name__} is not allowed")
        try:
            return fn(a, b)
        except ZeroDivisionError:
            raise CalcError("division by zero") from None
        except (OverflowError, ValueError) as exc:
            raise CalcError(f"arithmetic: {exc}") from None

    def _subscript(self, node: ast.Subscript) -> Any:
        target = self.ev(node.value)
        if not isinstance(target, list):
            raise CalcError("only list variables can be subscripted")
        sl = node.slice
        if isinstance(sl, ast.Slice):
            if sl.step is not None:
                raise CalcError("slice steps are not allowed")
            return target[_const_int(sl.lower) : _const_int(sl.upper)]
        idx = cast(int, _const_int(sl))  # sl is not None, so an int (or CalcError)
        try:
            return target[idx]
        except IndexError:
            raise CalcError(f"index {idx} out of range") from None

    def _call(self, node: ast.Call) -> Any:
        if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS:
            raise CalcError(f"function not allowed; allowed: {sorted(FUNCTIONS)}")
        if node.keywords:
            raise CalcError("keyword arguments are not allowed")
        args = [self.ev(a) for a in node.args]
        try:
            return FUNCTIONS[node.func.id](*args)
        except CalcError:
            raise
        except (TypeError, ValueError, ArithmeticError, statistics.StatisticsError) as exc:
            raise CalcError(f"{node.func.id}(): {exc}") from None


def _power(a: float, b: float) -> float:
    if abs(b) > MAX_EXPONENT:
        raise CalcError(f"exponent larger than {MAX_EXPONENT}")
    try:
        return a**b
    except (OverflowError, ZeroDivisionError, ValueError) as exc:
        raise CalcError(f"power: {exc}") from None


def _parse(expression: str, variables: dict[str, Any]) -> ast.Expression:
    if not isinstance(expression, str) or not expression.strip():
        raise CalcError("empty expression")
    if len(expression) > MAX_EXPRESSION:
        raise CalcError(f"expression longer than {MAX_EXPRESSION} characters")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise CalcError(f"syntax error: {exc.msg}") from None
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise CalcError(f"expression has more than {MAX_NODES} nodes")
    for name, value in variables.items():
        if isinstance(value, list) and len(value) > MAX_LIST:
            raise CalcError(f"variable {name!r} has more than {MAX_LIST} values")
    return tree


def _non_data_constants(tree: ast.AST) -> set[int]:
    """Subscript indexes and round()'s digits are not data: not reported as constants."""
    index_consts = {
        id(n)
        for s in ast.walk(tree)
        if isinstance(s, ast.Subscript)
        for n in ast.walk(s.slice)
        if isinstance(n, ast.Constant)
    }
    index_consts |= {
        id(n)
        for c in ast.walk(tree)
        if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == "round"
        for a in c.args[1:]
        for n in ast.walk(a)
        if isinstance(n, ast.Constant)
    }
    return index_consts


def evaluate(expression: str, variables: dict[str, Any]) -> tuple[float, list[float]]:
    """Return (result, numeric constants written in the expression)."""
    tree = _parse(expression, variables)
    index_consts = _non_data_constants(tree)
    result = _Evaluator(variables).ev(tree)
    if isinstance(result, list):
        raise CalcError("expression must produce a single number (wrap lists in a function)")
    result = _num(result)
    if not math.isfinite(result):
        raise CalcError("result is not finite")
    data_consts = [
        float(cast(float, n.value)) for n in ast.walk(tree) if isinstance(n, ast.Constant) and id(n) not in index_consts
    ]
    return result, data_consts
