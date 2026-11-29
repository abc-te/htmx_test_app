from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import lru_cache
from typing import Any
from uuid import UUID


class FormulaError(ValueError):
    pass


# Excelの数式と同じ長さまで書ける。
MAX_FORMULA_LENGTH = 8192
MAX_FORMULA_TOKENS = 2500
# 括弧と関数の入れ子。式を読み取る場所によって、解釈できたりできなかったりしないようにする。
MAX_FORMULA_NESTING = 64
# 計算の段数。足し算を並べた場合も、1つごとに1段になる。
MAX_FORMULA_DEPTH = 250
PARSE_CACHE_SIZE = 512
TOKEN_RE = re.compile(
    r'\s*(?:(?P<number>\d+(?:\.\d+)?)|(?P<string>"(?:[^"\\]|\\.)*")|'
    r'(?P<reference>\[[A-Za-z_][A-Za-z0-9_]*\])|(?P<operator>>=|<=|!=|==|=|[+\-*/><(),])|'
    r'(?P<identifier>[A-Za-z_][A-Za-z0-9_]*)|(?P<invalid>.))'
)
NUMBER_RE = re.compile(r"\s*[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?\s*", re.ASCII)
ALLOWED_FUNCTIONS = {
    "IF", "ROUND", "CONCAT", "COALESCE", "ABS", "MIN", "MAX", "LOOKUP", "LOOKUPASOF",
    "AND", "OR", "NOT", "ISBLANK", "SUMIFS", "COUNTIFS",
}
AGGREGATE_FUNCTIONS = {"SUMIFS", "COUNTIFS"}
MAX_AGGREGATE_CONDITIONS = 3
MAX_ASOF_CONDITIONS = 6
COMPARISONS = {"=", "==", "!=", ">", ">=", "<", "<="}
CONDITION_FUNCTIONS = {"AND", "OR", "NOT", "ISBLANK"}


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


@dataclass(frozen=True)
class AggregateSpec:
    """別の表の合計・件数。conditionsは（列, 比べる値の構文木）で、すべて一致する行が対象。"""

    function: str
    table_name: str
    sum_column: str
    conditions: tuple[tuple[str, tuple], ...]

    @property
    def references(self) -> list[str]:
        return [node[1] for _, node in self.conditions if node[0] == "reference"]

    @property
    def columns(self) -> set[str]:
        return {column for column, _ in self.conditions} | ({self.sum_column} if self.sum_column else set())


@dataclass(frozen=True)
class AsOfSpec:
    """基準日に有効な版の値。conditionsは（列, 比べる値の構文木）で、版を区別する列のすべて。"""

    table_name: str
    result_column: str
    basis: str
    conditions: tuple[tuple[str, tuple], ...]

    @property
    def references(self) -> list[str]:
        return [node[1] for _, node in self.conditions if node[0] == "reference"]

    @property
    def columns(self) -> set[str]:
        return {self.result_column, *(column for column, _ in self.conditions)}

    @property
    def payload_name(self) -> str:
        """画面へ渡す版の名前。frontend/src/formula.js と合わせる。"""
        parts = [column if node[0] == "reference" else f"{column}={_text(node[1])}" for column, node in self.conditions]
        return "|".join(["LOOKUPASOF", self.table_name, self.result_column, *parts])


class LookupResolver:
    """LOOKUP と LOOKUPASOF の値を返す。"""

    def __init__(self, single: Callable[[str, str, Any, str], Any], as_of: Callable[[AsOfSpec, dict[str, Any]], Any]):
        self._single = single
        self.as_of = as_of

    def __call__(self, table_name: str, key_column: str, value: Any, result_column: str) -> Any:
        return self._single(table_name, key_column, value, result_column)


class Parser:
    def __init__(self, source: str):
        self.tokens = []
        self.positions: list[int] = []
        self.references: set[str] = set()
        self.nesting = 0
        self.index = 0
        position = 0
        while position < len(source):
            match = TOKEN_RE.match(source, position)
            if not match:
                raise FormulaError("数式を解析できません。")
            position = match.end()
            kind = match.lastgroup
            value = match.group(kind)
            if kind == "invalid":
                raise FormulaError(f"使用できない文字です: {value}{line_hint(source, match.start(kind))}")
            self.positions.append(match.start(kind))
            if kind == "reference":
                value = value[1:-1]
                self.references.add(value)
            self.tokens.append((kind, value))
        if len(self.tokens) > MAX_FORMULA_TOKENS:
            raise FormulaError("数式が長すぎます。")
        self.tokens.append(("eof", ""))
        self.positions.append(len(source))

    def enter(self) -> None:
        self.nesting += 1
        if self.nesting > MAX_FORMULA_NESTING:
            raise FormulaError(f"数式の入れ子は{MAX_FORMULA_NESTING}段までです。")

    def leave(self) -> None:
        self.nesting -= 1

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
        while self.current()[1] in COMPARISONS:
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
            return ("unary", "+", self.unary())
        return self.primary()

    def primary(self):
        kind, value = self.current()
        if kind == "number":
            self.index += 1
            return ("literal", Decimal(value))
        if kind == "string":
            self.index += 1
            try:
                return ("literal", json.loads(value))
            except json.JSONDecodeError as exc:
                raise FormulaError(f"文字列の書き方が正しくありません: {value}") from exc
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
            self.enter()
            if not self.accept(")"):
                while True:
                    arguments.append(self.comparison())
                    if self.accept(")"):
                        break
                    if not self.accept(","):
                        raise FormulaError("関数の引数をカンマで区切ってください。")
            self.leave()
            return ("call", name, tuple(arguments))
        if self.accept("("):
            self.enter()
            node = self.comparison()
            if not self.accept(")"):
                raise FormulaError("閉じ括弧がありません。")
            self.leave()
            return node
        raise FormulaError(f"数式の構文が正しくありません: {value}")


@lru_cache(maxsize=PARSE_CACHE_SIZE)
def parse_formula(source: str) -> Formula:
    """式を構文木にする。解釈は計算より時間がかかるため、結果を使い回す（構文木は変更しないこと）。"""
    if len(source) > MAX_FORMULA_LENGTH:
        raise FormulaError(f"数式は{MAX_FORMULA_LENGTH}文字以内で入力してください。")
    source = source.rstrip()
    parser = Parser(source)
    try:
        formula = parser.parse()
    except RecursionError as exc:
        raise FormulaError("数式の入れ子が深すぎます。") from exc
    except FormulaError as exc:
        raise FormulaError(f"{exc}{line_hint(source, parser.positions[parser.index])}") from exc
    if tree_depth(formula.tree) > MAX_FORMULA_DEPTH:
        raise FormulaError(f"計算が続きすぎています（{MAX_FORMULA_DEPTH}段まで）。列を分けるか、別の表の値にしてください。")
    return formula


def line_hint(source: str, position: int) -> str:
    """複数行の式で、誤りのある行を示す。"""
    if "\n" not in source:
        return ""
    return f"（{source.count(chr(10), 0, position) + 1}行目付近）"


def tree_depth(tree) -> int:
    deepest, stack = 0, [(tree, 1)]
    while stack:
        node, depth = stack.pop()
        deepest = max(deepest, depth)
        children = node[2] if node[0] == "call" else node[2:] if node[0] in {"binary", "unary"} else ()
        stack.extend((child, depth + 1) for child in children)
    return deepest


def is_condition(formula: Formula) -> bool:
    """真偽を返す式か（入力ルールとして使えるか）を構文から判定する。"""

    def check(node) -> bool:
        if node[0] == "binary":
            return node[1] in COMPARISONS
        if node[0] == "call":
            name, arguments = node[1], node[2]
            if name in CONDITION_FUNCTIONS:
                return True
            if name == "IF" and len(arguments) == 3:
                return check(arguments[1]) and check(arguments[2])
        return False

    return check(formula.tree)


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


def asof_spec(node) -> AsOfSpec:
    """LOOKUPASOF の呼び出しを読み取る。"""
    arguments = node[2]

    def text(item) -> bool:
        return item[0] == "literal" and isinstance(item[1], str)

    pairs = arguments[3:]
    valid = (
        len(arguments) >= 5
        and text(arguments[0])
        and text(arguments[1])
        and arguments[2][0] == "reference"
        and len(pairs) % 2 == 0
        and len(pairs) // 2 <= MAX_ASOF_CONDITIONS
        and all(text(item) for item in pairs[::2])
        and all(item[0] in {"reference", "literal"} and item[1] != "" for item in pairs[1::2])
    )
    if not valid:
        raise FormulaError(
            'LOOKUPASOFは LOOKUPASOF("テーブル", "取得列", [基準日], "条件の列", [現在列], ...) で指定してください。'
            f"条件は{MAX_ASOF_CONDITIONS}組までです。"
        )
    return AsOfSpec(
        arguments[0][1], arguments[1][1], arguments[2][1],
        tuple((column[1], value) for column, value in zip(pairs[::2], pairs[1::2], strict=True)),
    )


def asof_specs(formula: Formula | str) -> tuple[AsOfSpec, ...]:
    parsed = parse_formula(formula) if isinstance(formula, str) else formula
    found: list[AsOfSpec] = []

    def visit(node) -> None:
        if node[0] == "call":
            if node[1] == "LOOKUPASOF":
                spec = asof_spec(node)
                if spec not in found:
                    found.append(spec)
                return
            for argument in node[2]:
                visit(argument)
        elif node[0] == "binary":
            visit(node[2])
            visit(node[3])
        elif node[0] == "unary":
            visit(node[2])

    visit(parsed.tree)
    return tuple(found)


def aggregate_spec(node) -> AggregateSpec:
    """SUMIFS / COUNTIFS の呼び出しを読み取る。"""
    name, arguments = node[1], list(node[2])
    head = 2 if name == "SUMIFS" else 1
    usage = (
        'SUMIFSは SUMIFS("テーブル", "合計する列", "条件の列", [現在列], ...) で指定してください。'
        if name == "SUMIFS"
        else 'COUNTIFSは COUNTIFS("テーブル", "条件の列", [現在列], ...) で指定してください。'
    )

    def text(item) -> bool:
        return item[0] == "literal" and isinstance(item[1], str)

    pairs = arguments[head:]
    valid = (
        len(arguments) >= head
        and all(text(item) for item in arguments[:head])
        and len(pairs) % 2 == 0
        and len(pairs) // 2 <= MAX_AGGREGATE_CONDITIONS
        and all(text(item) for item in pairs[::2])
        and all(item[0] in {"reference", "literal"} for item in pairs[1::2])
    )
    if not valid:
        raise FormulaError(f"{usage}条件は{MAX_AGGREGATE_CONDITIONS}組までです。")
    return AggregateSpec(
        name,
        arguments[0][1],
        arguments[1][1] if name == "SUMIFS" else "",
        tuple((column[1], value) for column, value in zip(pairs[::2], pairs[1::2], strict=True)),
    )


def aggregate_specs(formula: Formula | str) -> tuple[AggregateSpec, ...]:
    parsed = parse_formula(formula) if isinstance(formula, str) else formula
    found: list[AggregateSpec] = []

    def visit(node) -> None:
        if node[0] == "call":
            if node[1] in AGGREGATE_FUNCTIONS:
                spec = aggregate_spec(node)
                if spec not in found:
                    found.append(spec)
                return
            for argument in node[2]:
                visit(argument)
        elif node[0] == "binary":
            visit(node[2])
            visit(node[3])
        elif node[0] == "unary":
            visit(node[2])

    visit(parsed.tree)
    return tuple(found)


def _blank(value: Any) -> bool:
    return value is None or value == ""


def _number(value: Any) -> Decimal:
    if _blank(value):
        return Decimal(0)
    if isinstance(value, bool):
        return Decimal(1 if value else 0)
    if isinstance(value, Decimal) and value.is_finite():
        return value
    if isinstance(value, (int, float, str)) and NUMBER_RE.fullmatch(str(value)):
        return Decimal(str(value).strip())
    raise FormulaError("数値ではない値を計算に使用しています。")


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, Decimal)):
        number = _number(value)
        text = format(number, "f")
        return text.rstrip("0").rstrip(".") if "." in text else text
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    return str(value)


def _truth(value: Any) -> bool | None:
    if _blank(value):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        return _number(value) != 0
    raise FormulaError("条件として判定できない値です。")


def _comparable(left: Any, right: Any) -> tuple[Any, Any]:
    # 画面では文字列として扱う型。
    left, right = (
        _text(value) if isinstance(value, (UUID, time)) else value for value in (left, right)
    )
    if isinstance(left, bool) or isinstance(right, bool):
        if isinstance(left, bool) and isinstance(right, bool):
            return left, right
    elif isinstance(left, (int, float, Decimal)) and isinstance(right, (int, float, Decimal)):
        return _number(left), _number(right)
    elif isinstance(left, str) and isinstance(right, str):
        return left, right
    elif isinstance(left, date) or isinstance(right, date):
        return _temporal(left), _temporal(right)
    raise FormulaError("型の異なる値は比較できません。")


def _temporal(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    raise FormulaError("日付として比較できない値です。")


def _compare(operator: str, left: Any, right: Any) -> bool | None:
    equality = operator in {"=", "==", "!="}
    if _blank(left) or _blank(right):
        if not equality:
            return None
        same = _blank(left) and _blank(right)
    else:
        left, right = _comparable(left, right)
        if not equality:
            try:
                if operator == ">":
                    return left > right
                if operator == ">=":
                    return left >= right
                if operator == "<":
                    return left < right
                return left <= right
            except TypeError as exc:
                raise FormulaError("比較できない値です。") from exc
        same = left == right
    return not same if operator == "!=" else same


def _round(value: Any, digits_value: Any) -> Decimal:
    digits = int(_number(digits_value))
    if abs(digits) > 15:
        raise FormulaError("ROUNDの桁数は-15から15で指定してください。")
    rounded = _number(value).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    # 0を足して「-0」と「1E+2」の表記をそろえる。
    return rounded + Decimal(0)


def evaluate_formula(
    formula: Formula | str,
    values: dict[str, Any],
    lookup: Callable[[str, str, Any, str], Any] | None = None,
    aggregate: Callable[[AggregateSpec, dict[str, Any]], Any] | None = None,
) -> Any:
    parsed = parse_formula(formula) if isinstance(formula, str) else formula

    def evaluate(node):
        kind = node[0]
        if kind == "literal":
            return node[1]
        if kind == "reference":
            return values.get(node[1])
        if kind == "unary":
            number = _number(evaluate(node[2]))
            return -number if node[1] == "-" else number
        if kind == "binary":
            operator, left_node, right_node = node[1:]
            left, right = evaluate(left_node), evaluate(right_node)
            if operator in COMPARISONS:
                return _compare(operator, left, right)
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
            return call(node[1], node[2])
        raise FormulaError("数式を評価できません。")

    def call(name, nodes):
        if name == "IF":
            if len(nodes) != 3:
                raise FormulaError("IFには3つの引数が必要です。")
            return evaluate(nodes[1] if _truth(evaluate(nodes[0])) else nodes[2])
        if name in AGGREGATE_FUNCTIONS:
            if aggregate is None:
                raise FormulaError("合計・件数は、入力ルールでだけ使えます。")
            spec = aggregate_spec(("call", name, nodes))
            return aggregate(spec, values)
        if name == "LOOKUPASOF":
            resolve = getattr(lookup, "as_of", None)
            if resolve is None:
                raise FormulaError("別テーブル参照を利用できません。")
            return resolve(asof_spec(("call", name, nodes)), values)
        args = [evaluate(item) for item in nodes]
        if name == "LOOKUP" and len(args) == 4:
            if lookup is None:
                raise FormulaError("別テーブル参照を利用できません。")
            return lookup(str(args[0]), str(args[1]), args[2], str(args[3]))
        if name in {"AND", "OR"} and args:
            truths = [_truth(value) for value in args]
            decisive = name == "OR"
            if decisive in truths:
                return decisive
            return None if None in truths else not decisive
        if name == "NOT" and len(args) == 1:
            truth = _truth(args[0])
            return None if truth is None else not truth
        if name == "ISBLANK" and len(args) == 1:
            return _blank(args[0])
        if name == "ROUND" and len(args) in {1, 2}:
            return _round(args[0], args[1] if len(args) == 2 else 0)
        if name == "CONCAT":
            return "".join(_text(value) for value in args)
        if name == "COALESCE":
            return next((value for value in args if not _blank(value)), None)
        if name == "ABS" and len(args) == 1:
            return abs(_number(args[0]))
        if name in {"MIN", "MAX"} and args:
            numbers = [_number(value) for value in args]
            return min(numbers) if name == "MIN" else max(numbers)
        raise FormulaError(f"未対応の関数または引数です: {name}")

    try:
        return evaluate(parsed.tree)
    except (ArithmeticError, InvalidOperation) as exc:
        raise FormulaError("計算できる範囲を超えています。") from exc


def format_value(value: Any) -> str:
    """計算結果を、人が読める桁数の文字列にする。"""
    if value is None:
        return "空欄"
    if isinstance(value, Decimal):
        rounded = round(value, 6) if abs(value) < Decimal(10) ** 15 else value
        return _text(rounded)
    return _text(value)


def check_condition(
    formula: Formula,
    values: dict[str, Any],
    lookup: Callable[[str, str, Any, str], Any] | None = None,
    aggregate: Callable[[AggregateSpec, dict[str, Any]], Any] | None = None,
) -> bool:
    """入力ルールを満たすか。判定できない（null）場合は違反としない。"""
    return _truth(evaluate_formula(formula, values, lookup, aggregate)) is not False


def group_key(values: Iterable[Any]) -> tuple[str, ...]:
    """集計の単位を表す値。数値の表記の違い（1と1.00）をそろえる。"""
    return tuple(_text(value) for value in values)


def is_blank(value: Any) -> bool:
    return _blank(value)
