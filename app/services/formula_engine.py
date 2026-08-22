from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from collections.abc import Callable
from typing import Any


class FormulaError(ValueError):
    pass


TOKEN_RE = re.compile(
    r'\s*(?:(?P<number>\d+(?:\.\d+)?)|(?P<string>"(?:[^"\\]|\\.)*")|'
    r'(?P<reference>\[[A-Za-z_][A-Za-z0-9_]*\])|(?P<operator>>=|<=|!=|==|=|[+\-*/><(),])|'
    r'(?P<identifier>[A-Za-z_][A-Za-z0-9_]*)|(?P<invalid>.))'
)
ALLOWED_FUNCTIONS = {"IF", "ROUND", "CONCAT", "COALESCE", "ABS", "MIN", "MAX", "LOOKUP"}


@dataclass(frozen=True)
class Formula:
    tree: tuple
    references: frozenset[str]


@dataclass(frozen=True)
class LookupSpec:
    table_name: str
    key_column: str
    local_reference: str
    result_column: str


class Parser:
    def __init__(self, source: str):
        self.tokens = []
        self.references: set[str] = set()
        position = 0
        while position < len(source):
            match = TOKEN_RE.match(source, position)
            if not match:
                raise FormulaError("数式を解析できません。")
            position = match.end()
            kind = match.lastgroup
            value = match.group(kind)
            if kind == "invalid":
                raise FormulaError(f"使用できない文字です: {value}")
            if kind == "reference":
                value = value[1:-1]
                self.references.add(value)
            self.tokens.append((kind, value))
        self.tokens.append(("eof", ""))
        self.index = 0

    def current(self):
        return self.tokens[self.index]

    def accept(self, value: str) -> bool:
        if self.current()[1] == value:
            self.index += 1
            return True
        return False

    def parse(self) -> Formula:
        if self.current()[0] == "eof":
            raise FormulaError("数式を入力してください。")
        tree = self.comparison()
        if self.current()[0] != "eof":
            raise FormulaError(f"数式の構文が正しくありません: {self.current()[1]}")
        return Formula(tree, frozenset(self.references))

    def comparison(self):
        node = self.additive()
        while self.current()[1] in {"=", "==", "!=", ">", ">=", "<", "<="}:
            operator = self.current()[1]
            self.index += 1
            node = ("binary", operator, node, self.additive())
        return node

    def additive(self):
        node = self.multiplicative()
        while self.current()[1] in {"+", "-"}:
            operator = self.current()[1]
            self.index += 1
            node = ("binary", operator, node, self.multiplicative())
        return node

    def multiplicative(self):
        node = self.unary()
        while self.current()[1] in {"*", "/"}:
            operator = self.current()[1]
            self.index += 1
            node = ("binary", operator, node, self.unary())
        return node

    def unary(self):
        if self.accept("-"):
            return ("unary", "-", self.unary())
        if self.accept("+"):
            return self.unary()
        return self.primary()

    def primary(self):
        kind, value = self.current()
        if kind == "number":
            self.index += 1
            return ("literal", Decimal(value))
        if kind == "string":
            self.index += 1
            return ("literal", json.loads(value))
        if kind == "reference":
            self.index += 1
            return ("reference", value)
        if kind == "identifier":
            self.index += 1
            name = value.upper()
            if name not in ALLOWED_FUNCTIONS:
                raise FormulaError(f"未対応の関数です: {name}")
            if not self.accept("("):
                raise FormulaError("関数名の後には ( が必要です。")
            arguments = []
            if not self.accept(")"):
                while True:
                    arguments.append(self.comparison())
                    if self.accept(")"):
                        break
                    if not self.accept(","):
                        raise FormulaError("関数の引数をカンマで区切ってください。")
            return ("call", name, tuple(arguments))
        if self.accept("("):
            node = self.comparison()
            if not self.accept(")"):
                raise FormulaError("閉じ括弧がありません。")
            return node
        raise FormulaError(f"数式の構文が正しくありません: {value}")


def parse_formula(source: str) -> Formula:
    return Parser(source.strip()).parse()


def lookup_specs(formula: Formula | str) -> tuple[LookupSpec, ...]:
    parsed = parse_formula(formula) if isinstance(formula, str) else formula
    found: list[LookupSpec] = []

    def visit(node) -> None:
        if node[0] == "call":
            name, arguments = node[1], node[2]
            if name == "LOOKUP":
                valid = (
                    len(arguments) == 4
                    and arguments[0][0] == "literal"
                    and isinstance(arguments[0][1], str)
                    and arguments[1][0] == "literal"
                    and isinstance(arguments[1][1], str)
                    and arguments[2][0] == "reference"
                    and arguments[3][0] == "literal"
                    and isinstance(arguments[3][1], str)
                )
                if not valid:
                    raise FormulaError(
                        'LOOKUPは LOOKUP("テーブル", "検索列", [現在列], "取得列") で指定してください。'
                    )
                found.append(
                    LookupSpec(arguments[0][1], arguments[1][1], arguments[2][1], arguments[3][1])
                )
            for argument in arguments:
                visit(argument)
        elif node[0] == "binary":
            visit(node[2])
            visit(node[3])
        elif node[0] == "unary":
            visit(node[2])

    visit(parsed.tree)
    return tuple(found)


def _number(value: Any) -> Decimal:
    if value in (None, ""):
        return Decimal(0)
    if isinstance(value, bool):
        return Decimal(1 if value else 0)
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise FormulaError("数値ではない値を計算に使用しています。") from exc


def evaluate_formula(
    formula: Formula | str,
    values: dict[str, Any],
    lookup: Callable[[str, str, Any, str], Any] | None = None,
) -> Any:
    parsed = parse_formula(formula) if isinstance(formula, str) else formula

    def evaluate(node):
        kind = node[0]
        if kind == "literal":
            return node[1]
        if kind == "reference":
            return values.get(node[1])
        if kind == "unary":
            return -_number(evaluate(node[2]))
        if kind == "binary":
            operator, left_node, right_node = node[1:]
            left, right = evaluate(left_node), evaluate(right_node)
            if operator in {"=", "==", "!=", ">", ">=", "<", "<="}:
                operations = {
                    "=": lambda: left == right,
                    "==": lambda: left == right,
                    "!=": lambda: left != right,
                    ">": lambda: left > right,
                    ">=": lambda: left >= right,
                    "<": lambda: left < right,
                    "<=": lambda: left <= right,
                }
                try:
                    return operations[operator]()
                except TypeError as exc:
                    raise FormulaError("比較できない値です。") from exc
            a, b = _number(left), _number(right)
            if operator == "+":
                return a + b
            if operator == "-":
                return a - b
            if operator == "*":
                return a * b
            if b == 0:
                raise FormulaError("0で除算できません。")
            return a / b
        if kind == "call":
            name, nodes = node[1], node[2]
            if name == "IF":
                if len(nodes) != 3:
                    raise FormulaError("IFには3つの引数が必要です。")
                return evaluate(nodes[1]) if bool(evaluate(nodes[0])) else evaluate(nodes[2])
            args = [evaluate(item) for item in nodes]
            if name == "LOOKUP" and len(args) == 4:
                if lookup is None:
                    raise FormulaError("別テーブル参照を利用できません。")
                return lookup(str(args[0]), str(args[1]), args[2], str(args[3]))
            if name == "ROUND" and len(args) in {1, 2}:
                digits = int(_number(args[1])) if len(args) == 2 else 0
                return _number(args[0]).quantize(Decimal(1).scaleb(-digits))
            if name == "CONCAT":
                return "".join("" if value is None else str(value) for value in args)
            if name == "COALESCE":
                return next((value for value in args if value not in (None, "")), None)
            if name == "ABS" and len(args) == 1:
                return abs(_number(args[0]))
            if name in {"MIN", "MAX"} and args:
                numbers = [_number(value) for value in args]
                return min(numbers) if name == "MIN" else max(numbers)
            raise FormulaError(f"未対応の関数または引数です: {name}")
        raise FormulaError("数式を評価できません。")

    return evaluate(parsed.tree)
