"""入力ルールを、式を書かずに選択肢から組み立てる。

組み立てた結果は通常の条件式として保存する。編集時は条件式を読み取って選択肢へ戻すため、
選択肢専用の保存項目は持たない。戻せない式は「式を書く」として扱う。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Any

from app.services.formula_engine import FormulaError, parse_formula

KINDS = ("range", "compare", "lookup")
OPERATORS = {
    ">=": "以上", "<=": "以下", ">": "より大きい値", "<": "未満", "=": "と同じ値", "!=": "と異なる値",
}
DATE_OPERATORS = {
    ">=": "以降", "<=": "以前", ">": "より後", "<": "より前", "=": "と同じ日", "!=": "と異なる日",
}
CALCULATIONS = {"+": "＋", "-": "－", "*": "×", "/": "÷"}
NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?", re.ASCII)


@dataclass(frozen=True)
class RuleChoice:
    kind: str
    target: str
    required: bool = False
    minimum: str = ""
    maximum: str = ""
    operator: str = ""
    other: str = ""
    calculation: str = ""
    calculation_value: str = ""
    lookup_table: str = ""
    lookup_key: str = ""
    lookup_reference: str = ""
    lookup_result: str = ""


@dataclass(frozen=True)
class Labels:
    """説明文に使う名前。列は物理名、参照先は(テーブル名, 物理列名)で引く。"""

    columns: dict[str, str] = field(default_factory=dict)
    tables: dict[str, str] = field(default_factory=dict)
    table_columns: dict[tuple[str, str], str] = field(default_factory=dict)


def valid_literal(value: str, family: str) -> bool:
    if family == "number":
        return bool(NUMBER_RE.fullmatch(value))
    if family == "date":
        try:
            date.fromisoformat(value)
        except ValueError:
            return False
        return len(value) == 10
    return False


def _literal(value: str) -> str:
    return value if NUMBER_RE.fullmatch(value) else f'"{value}"'


def build_expression(choice: RuleChoice) -> str:
    target = f"[{choice.target}]"
    conditions = [f"NOT(ISBLANK({target}))"] if choice.required else []
    if choice.kind == "range":
        if choice.minimum:
            conditions.append(f"{target} >= {_literal(choice.minimum)}")
        if choice.maximum:
            conditions.append(f"{target} <= {_literal(choice.maximum)}")
    else:
        if choice.kind == "compare":
            operand = f"[{choice.other}]"
        else:
            operand = (
                f'LOOKUP("{choice.lookup_table}", "{choice.lookup_key}", '
                f'[{choice.lookup_reference}], "{choice.lookup_result}")'
            )
        if choice.calculation:
            operand += f" {choice.calculation} {choice.calculation_value}"
        conditions.append(f"{target} {choice.operator} {operand}")
    return conditions[0] if len(conditions) == 1 else f"AND({', '.join(conditions)})"


def _literal_value(node) -> str | None:
    if node[0] == "unary" and node[1] == "-":
        value = _literal_value(node[2])
        return f"-{value}" if value and NUMBER_RE.fullmatch(value) else None
    if node[0] != "literal":
        return None
    if isinstance(node[1], Decimal):
        return format(node[1], "f")
    return node[1] if valid_literal(node[1], "date") else None


def parse_choice(expression: str, target: str) -> RuleChoice | None:
    """条件式を選択肢へ戻す。組み立てで作れない形ならNone。"""
    try:
        tree = parse_formula(expression).tree
    except FormulaError:
        return None
    reference = ("reference", target)
    not_blank = ("call", "NOT", (("call", "ISBLANK", (reference,)),))
    conditions = list(tree[2]) if tree[0] == "call" and tree[1] == "AND" else [tree]
    required = bool(conditions) and conditions[0] == not_blank
    if required:
        conditions = conditions[1:]
    if any(node[0] != "binary" or node[2] != reference for node in conditions):
        return None
    if required and not conditions:
        return RuleChoice("range", target, required=True)

    limits = [(node[1], _literal_value(node[3])) for node in conditions]
    if all(value is not None for _, value in limits):
        operators = [operator for operator, _ in limits]
        if operators in ([">="], ["<="], [">=", "<="], ["<=", ">="]):
            values = dict(limits)
            return RuleChoice(
                "range", target, required, minimum=values.get(">=") or "", maximum=values.get("<=") or ""
            )
        return None
    if len(conditions) != 1:
        return None

    operator, operand = conditions[0][1], conditions[0][3]
    if operator == "==":
        operator = "="
    if operator not in OPERATORS:
        return None
    choice = RuleChoice("compare", target, required, operator=operator)
    if operand[0] == "binary" and operand[1] in CALCULATIONS:
        value = _literal_value(operand[3])
        if value is None or not NUMBER_RE.fullmatch(value):
            return None
        choice = replace(choice, calculation=operand[1], calculation_value=value)
        operand = operand[2]
    if operand[0] == "reference":
        return replace(choice, other=operand[1])
    if operand[0] == "call" and operand[1] == "LOOKUP" and len(operand[2]) == 4:
        table, key, local, result = operand[2]
        if local[0] == "reference" and all(
            node[0] == "literal" and isinstance(node[1], str) for node in (table, key, result)
        ):
            return replace(
                choice, kind="lookup", lookup_table=table[1], lookup_key=key[1],
                lookup_reference=local[1], lookup_result=result[1],
            )
    return None


def describe(choice: RuleChoice, labels: Labels, family: str) -> str:
    target = labels.columns.get(choice.target, choice.target)
    parts = ["空欄以外"] if choice.required else []
    if choice.kind == "range":
        words = DATE_OPERATORS if family == "date" else OPERATORS
        if choice.minimum:
            parts.append(f"{choice.minimum}{words['>=']}")
        if choice.maximum:
            parts.append(f"{choice.maximum}{words['<=']}")
    else:
        if choice.kind == "compare":
            operand = f"「{labels.columns.get(choice.other, choice.other)}」"
        else:
            table = labels.tables.get(choice.lookup_table, choice.lookup_table)
            column = labels.table_columns.get(
                (choice.lookup_table, choice.lookup_result), choice.lookup_result
            )
            operand = f"{table}の「{column}」"
        if choice.calculation:
            operand += f"{CALCULATIONS[choice.calculation]}{choice.calculation_value}"
            # 計算を含む数値の比較では、語のつながりを読みやすくする。
            operand = f"（{operand}）"
        words = DATE_OPERATORS if family == "date" else OPERATORS
        parts.append(f"{operand}{words[choice.operator]}")
    return f"「{target}」は{'、'.join(parts)}"


def form_values(choice: RuleChoice) -> dict[str, Any]:
    """画面の入力欄の名前に合わせた値。"""
    return {
        "kind": choice.kind,
        "required_value": choice.required,
        "min": choice.minimum,
        "max": choice.maximum,
        "operator": choice.operator,
        "other_column": choice.other,
        "calc": choice.calculation,
        "calc_value": choice.calculation_value,
        "lookup_reference": choice.lookup_reference,
        "lookup_table": choice.lookup_table,
        "lookup_key": choice.lookup_key,
        "lookup_result": choice.lookup_result,
    }


def choice_from_form(form: dict[str, Any], target: str) -> RuleChoice:
    def text(name: str) -> str:
        return str(form.get(name) or "").strip()

    calculation = text("calc")
    return RuleChoice(
        kind=text("kind"),
        target=target,
        required=text("required_value") in {"on", "true"},
        minimum=text("min"),
        maximum=text("max"),
        operator=text("operator"),
        other=text("other_column"),
        calculation=calculation,
        calculation_value=text("calc_value") if calculation else "",
        lookup_table=text("lookup_table"),
        lookup_key=text("lookup_key"),
        lookup_reference=text("lookup_reference"),
        lookup_result=text("lookup_result"),
    )
