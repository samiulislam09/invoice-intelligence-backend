"""Works out simple spreadsheet formulas.

Excel stores the result next to each formula, but files written by scripts often have the formula only.
Covered: numbers, cells of the same sheet, + - * / %, brackets, SUM, PRODUCT and ROUND. Anything else stays
empty, so that a person is asked instead of a number being made up.
"""

import re
from collections.abc import Callable

_TOKEN = re.compile(
    r"\s*(?:(?P<range>\$?[A-Z]{1,3}\$?\d+:\$?[A-Z]{1,3}\$?\d+)|(?P<name>[A-Z]+)(?=\()|(?P<cell>\$?[A-Z]{1,3}\$?\d+)(?![\w!(])"
    r"|(?P<number>\d+(?:\.\d+)?|\.\d+)|(?P<op>[-+*/%(),]))",
    re.I,
)
_MAX_DEPTH = 50
_MAX_CELLS = 2_000_000  # per sheet, for all ranges together


class _Unsupported(Exception):
    pass


def _position(ref: str) -> tuple[int, int]:
    m = re.fullmatch(r"([A-Z]+)(\d+)", ref.replace("$", "").upper())
    column = 0
    for c in m[1]:
        column = column * 26 + ord(c) - 64
    return int(m[2]) - 1, column - 1


def fill_missing(values: list[list], formulas: list[list]) -> None:
    """Fill the empty cells of `values` that have a formula, in place."""
    budget = _MAX_CELLS
    open_cells: set[tuple[int, int]] = set()
    failed: set[tuple[int, int]] = set()

    def look_up(y: int, x: int):
        if y < len(values) and x < len(values[y]) and values[y][x] is not None:
            return values[y][x]
        formula = formulas[y][x] if y < len(formulas) and x < len(formulas[y]) else None
        if not isinstance(formula, str) or not formula.startswith("="):
            return None
        if (y, x) in failed or (y, x) in open_cells or len(open_cells) >= _MAX_DEPTH:
            raise _Unsupported  # known to fail, circular or too deep
        open_cells.add((y, x))
        try:
            values[y][x] = round(_Parser(formula[1:], number, cells).result(), 6)
        except (_Unsupported, ArithmeticError):
            failed.add((y, x))
            raise _Unsupported from None
        finally:
            open_cells.discard((y, x))
        return values[y][x]

    def number(ref: str) -> float:
        value = look_up(*_position(ref))
        if value is None:
            return 0.0
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise _Unsupported
        return float(value)

    def cells(ref: str) -> list[float]:
        nonlocal budget
        (y0, x0), (y1, x1) = (_position(r) for r in ref.split(":"))
        y1 = min(y1, len(values) - 1)
        budget -= max(0, y1 - y0 + 1) * max(0, x1 - x0 + 1)
        if budget < 0:
            raise _Unsupported
        found = [look_up(y, x) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]
        return [float(v) for v in found if isinstance(v, int | float) and not isinstance(v, bool)]  # as Excel does

    for y, row in enumerate(formulas):
        for x, formula in enumerate(row):
            if isinstance(formula, str) and formula.startswith("="):
                try:
                    look_up(y, x)
                except _Unsupported:
                    pass


class _Parser:
    def __init__(self, text: str, number: Callable[[str], float], cells: Callable[[str], list[float]]):
        self.tokens: list[tuple[str, str]] = []
        self.at, self.number, self.cells = 0, number, cells
        text, end = text.strip(), 0
        while end < len(text):
            m = _TOKEN.match(text, end)
            if not m or len(self.tokens) > 500:
                raise _Unsupported
            self.tokens.append((m.lastgroup, m[m.lastgroup].upper()))
            end = m.end()

    def result(self) -> float:
        value = self._sum(0)
        if self.at != len(self.tokens):
            raise _Unsupported
        return value

    def _next(self) -> tuple[str, str]:
        if self.at >= len(self.tokens):
            raise _Unsupported
        self.at += 1
        return self.tokens[self.at - 1]

    def _accept(self, *ops: str) -> str | None:
        if self.at < len(self.tokens) and self.tokens[self.at][0] == "op" and self.tokens[self.at][1] in ops:
            self.at += 1
            return self.tokens[self.at - 1][1]
        return None

    def _sum(self, depth: int) -> float:
        if depth > _MAX_DEPTH:
            raise _Unsupported
        value = self._product(depth)
        while op := self._accept("+", "-"):
            right = self._product(depth)
            value = value + right if op == "+" else value - right
        return value

    def _product(self, depth: int) -> float:
        value = self._single(depth)
        while op := self._accept("*", "/"):
            right = self._single(depth)
            value = value * right if op == "*" else value / right
        return value

    def _single(self, depth: int) -> float:
        sign = 1
        while op := self._accept("+", "-"):
            sign = -sign if op == "-" else sign
        kind, text = self._next()
        if kind == "number":
            value = float(text)
        elif kind == "cell":
            value = self.number(text)
        elif kind == "name":
            value = self._call(text, depth + 1)
        elif text == "(":
            value = self._sum(depth + 1)
            self._close()
        else:
            raise _Unsupported
        while self._accept("%"):
            value /= 100
        return sign * value

    def _close(self) -> None:
        if not self._accept(")"):
            raise _Unsupported

    def _call(self, name: str, depth: int) -> float:
        self._next()  # the bracket
        groups: list[list[float]] = []
        while True:
            if self.at < len(self.tokens) and self.tokens[self.at][0] == "range":
                groups.append(self.cells(self._next()[1]))
            else:
                groups.append([self._sum(depth)])
            if not self._accept(","):
                break
        self._close()
        numbers = [n for g in groups for n in g]
        if name == "SUM":
            return sum(numbers)
        if name == "PRODUCT" and numbers:
            value = 1.0
            for n in numbers:
                value *= n
            return value
        if name == "ROUND" and len(groups) == 2 and len(numbers) == 2 and 0 <= numbers[1] <= 10:
            scale = 10 ** int(numbers[1])
            return int(abs(numbers[0]) * scale + 0.5 + 1e-9) / scale * (1 if numbers[0] >= 0 else -1)
        raise _Unsupported
