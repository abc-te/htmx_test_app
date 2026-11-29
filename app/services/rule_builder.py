"""入力ルールを、式を書かずに選択肢から組み立てる。

組み立てた結果は通常の条件式として保存する。編集時は条件式を読み取って選択肢へ戻すため、
選択肢専用の保存項目は持たない。戻せない式は「式を書く」として扱う。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Any

from app.services.formula_engine import (
    AGGREGATE_FUNCTIONS,
    COMPARISONS,
    MAX_AGGREGATE_CONDITIONS,
    MAX_ASOF_CONDITIONS,
    FormulaError,
    aggregate_spec,
    asof_spec,
    parse_formula,
)

KINDS = ("range", "compare", "lookup", "calculate")
MAX_TERMS = 8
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
    # 指定すると、この列の日に有効な値（LOOKUPASOF）と比べる。
    lookup_basis: str = ""


@dataclass(frozen=True)
class Term:
    """計算に使う値。列、別の表の値（今の値、ある日に有効な値）、別の表の合計・件数、決まった数のいずれか。

    conditionsは合計・件数の条件、または版を区別する列で、（列, "column"か"value", この表の列か決まった値）。
    basisは、有効な値を選ぶ日の列。
    """

    kind: str
    value: str = ""
    table: str = ""
    key: str = ""
    reference: str = ""
    result: str = ""
    conditions: tuple[tuple[str, str, str], ...] = ()
    basis: str = ""

    def form(self) -> dict[str, Any]:
        return vars(self) | {
            "conditions": [
                {"column": column, "kind": kind, "value": value} for column, kind, value in self.conditions
            ]
        }


@dataclass(frozen=True)
class CalculationChoice:
    """計算結果の範囲。termsは上から順に計算する。formulaがあればそれを使う。"""

    target: str
    terms: tuple[tuple[str, Term], ...] = ()
    formula: str = ""
    minimum: Term | None = None
    maximum: Term | None = None
    blank_as_zero: bool = False
    required: bool = False
    kind: str = "calculate"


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
        elif choice.lookup_basis:
            operand = term_source(
                Term(
                    "asof", table=choice.lookup_table, result=choice.lookup_result, basis=choice.lookup_basis,
                    conditions=((choice.lookup_key, "column", choice.lookup_reference),),
                )
            )
        else:
            operand = (
                f'LOOKUP("{choice.lookup_table}", "{choice.lookup_key}", '
                f'[{choice.lookup_reference}], "{choice.lookup_result}")'
            )
        value = operand
        if choice.calculation:
            operand += f" {choice.calculation} {choice.calculation_value}"
        condition = f"{target} {choice.operator} {operand}"
        if choice.lookup_basis and choice.calculation:
            # 有効な版がないと、計算した結果が0になる。判定しないようにする。
            condition = f"OR(ISBLANK({value}), {condition})"
        conditions.append(condition)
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


def parse_choice(
    expression: str, target: str, own_tables: frozenset[str] = frozenset()
) -> RuleChoice | CalculationChoice | None:
    return _parse_simple(expression, target) or _parse_calculation(expression, target, own_tables)


def _parse_simple(expression: str, target: str) -> RuleChoice | None:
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
    guarded = None
    if len(conditions) == 1 and conditions[0][0] == "call" and conditions[0][1] == "OR" and len(conditions[0][2]) == 2:
        guard, body = conditions[0][2]
        if guard[0] == "call" and guard[1] == "ISBLANK" and len(guard[2]) == 1:
            guarded, conditions = guard[2][0], [body]
    if any(node[0] != "binary" or node[2] != reference for node in conditions):
        return None
    if required and not conditions:
        return RuleChoice("range", target, required=True)

    limits = [(node[1], _literal_value(node[3])) for node in conditions]
    if guarded is None and all(value is not None for _, value in limits):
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
    if operand[0] == "call" and operand[1] == "LOOKUPASOF":
        term = _node_term(operand)
        # 計算するときは、有効な版がない場合の条件が付いている形だけを選択肢へ戻す。
        if guarded != (operand if choice.calculation else None) or term is None:
            return None
        if len(term.conditions) != 1 or term.conditions[0][1] != "column":
            return None
        key, _, local = term.conditions[0]
        return replace(
            choice, kind="lookup", lookup_table=term.table, lookup_key=key, lookup_reference=local,
            lookup_result=term.result, lookup_basis=term.basis,
        )
    if guarded is not None:
        return None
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


def describe(choice: RuleChoice | CalculationChoice, labels: Labels, family: str) -> str:
    if isinstance(choice, CalculationChoice):
        return _describe_calculation(choice, labels)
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
            if choice.lookup_basis:
                operand += f"（「{labels.columns.get(choice.lookup_basis, choice.lookup_basis)}」の時点）"
        if choice.calculation:
            operand += f"{CALCULATIONS[choice.calculation]}{choice.calculation_value}"
            # 計算を含む数値の比較では、語のつながりを読みやすくする。
            operand = f"（{operand}）"
        words = DATE_OPERATORS if family == "date" else OPERATORS
        parts.append(f"{operand}{words[choice.operator]}")
    return f"「{target}」は{'、'.join(parts)}"


def form_values(choice: RuleChoice | CalculationChoice) -> dict[str, Any]:
    """画面の入力欄の名前に合わせた値。"""
    if isinstance(choice, CalculationChoice):
        return {
            "kind": "calculate",
            "required_value": choice.required,
            "blank_as_zero": choice.blank_as_zero,
            "calc_mode": "text" if choice.formula else "terms",
            "calc_formula": choice.formula,
            "terms": [{"operator": operator} | term.form() for operator, term in choice.terms],
            "limit_min": choice.minimum.form() if choice.minimum else None,
            "limit_max": choice.maximum.form() if choice.maximum else None,
        }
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
        "lookup_basis": choice.lookup_basis,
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
        lookup_basis=text("lookup_basis"),
    )


# ======== 計算結果の範囲

VALUE_FUNCTIONS = {"LOOKUP", "LOOKUPASOF"} | AGGREGATE_FUNCTIONS
PRECEDENCE = {"+": 1, "-": 1, "*": 2, "/": 2} | dict.fromkeys(COMPARISONS, 0)


def to_source(node) -> str:
    """構文木を式の文字列へ戻す。"""
    kind = node[0]
    if kind == "literal":
        return format(node[1], "f") if isinstance(node[1], Decimal) else json.dumps(node[1], ensure_ascii=False)
    if kind == "reference":
        return f"[{node[1]}]"
    if kind == "unary":
        inner = to_source(node[2])
        return f"{node[1]}({inner})" if node[2][0] == "binary" else f"{node[1]}{inner}"
    if kind == "call":
        return f"{node[1]}({', '.join(to_source(item) for item in node[2])})"
    operator, left, right = node[1:]
    left_source, right_source = to_source(left), to_source(right)
    if left[0] == "binary" and PRECEDENCE[left[1]] < PRECEDENCE[operator]:
        left_source = f"({left_source})"
    if right[0] == "binary" and PRECEDENCE[right[1]] <= PRECEDENCE[operator]:
        right_source = f"({right_source})"
    return f"{left_source} {operator} {right_source}"


def value_nodes(node) -> list:
    """式が参照する値（列とLOOKUP）を、出てくる順に重複なく返す。"""
    found = []

    def visit(item) -> None:
        if item[0] == "reference" or (item[0] == "call" and item[1] in VALUE_FUNCTIONS):
            if item not in found:
                found.append(item)
        elif item[0] == "call":
            for argument in item[2]:
                visit(argument)
        elif item[0] == "binary":
            visit(item[2])
            visit(item[3])
        elif item[0] == "unary":
            visit(item[2])

    visit(node)
    return found


def used_columns(node, own_tables: frozenset[str] = frozenset()) -> set[str]:
    """計算に使う、この表の列（別の表を探すための列、この表自身の集計に使う列を含む）。"""
    names = set()
    for item in value_nodes(node):
        if item[0] == "reference":
            names.add(item[1])
        elif item[1] in AGGREGATE_FUNCTIONS:
            try:
                spec = aggregate_spec(item)
            except FormulaError:
                continue
            names.update(spec.references)
            if spec.table_name in own_tables:
                names |= spec.columns
        elif item[1] == "LOOKUPASOF":
            try:
                period = asof_spec(item)
            except FormulaError:
                continue
            names.update([period.basis, *period.references])
        elif len(item[2]) == 4 and item[2][2][0] == "reference":
            names.add(item[2][2][1])
    return names


def term_source(term: Term) -> str:
    if term.kind == "column":
        return f"[{term.value}]"
    if term.kind == "lookup":
        return f'LOOKUP("{term.table}", "{term.key}", [{term.reference}], "{term.result}")'
    if term.kind in {"sum", "count", "asof"}:
        arguments = [json.dumps(term.table, ensure_ascii=False)]
        if term.kind != "count":
            arguments.append(json.dumps(term.result, ensure_ascii=False))
        if term.kind == "asof":
            arguments.append(f"[{term.basis}]")
        for column, kind, value in term.conditions:
            arguments.append(json.dumps(column, ensure_ascii=False))
            arguments.append(f"[{value}]" if kind == "column" else json.dumps(value, ensure_ascii=False))
        function = {"sum": "SUMIFS", "count": "COUNTIFS", "asof": "LOOKUPASOF"}[term.kind]
        return f"{function}({', '.join(arguments)})"
    return term.value


def _node_term(node) -> Term | None:
    if node[0] == "reference":
        return Term("column", node[1])
    value = _literal_value(node)
    if value is not None and NUMBER_RE.fullmatch(value):
        return Term("number", value)
    if node[0] == "call" and node[1] == "LOOKUP" and len(node[2]) == 4:
        table, key, local, result = node[2]
        if local[0] == "reference" and all(
            item[0] == "literal" and isinstance(item[1], str) for item in (table, key, result)
        ):
            return Term("lookup", table=table[1], key=key[1], reference=local[1], result=result[1])
    if node[0] == "call" and node[1] in AGGREGATE_FUNCTIONS:
        try:
            spec = aggregate_spec(node)
        except FormulaError:
            return None
        return Term(
            "sum" if node[1] == "SUMIFS" else "count",
            table=spec.table_name,
            result=spec.sum_column,
            conditions=_spec_conditions(spec),
        )
    if node[0] == "call" and node[1] == "LOOKUPASOF":
        try:
            spec = asof_spec(node)
        except FormulaError:
            return None
        return Term(
            "asof", table=spec.table_name, result=spec.result_column, basis=spec.basis,
            conditions=_spec_conditions(spec),
        )
    return None


def _spec_conditions(spec) -> tuple[tuple[str, str, str], ...]:
    return tuple(
        (column, "column", item[1])
        if item[0] == "reference"
        else (column, "value", format(item[1], "f") if isinstance(item[1], Decimal) else item[1])
        for column, item in spec.conditions
    )


def _node_terms(node) -> tuple[tuple[str, Term], ...] | None:
    """上から順に計算する形（左に深い木）なら、項の並びへ戻す。"""
    reversed_terms = []
    while node[0] == "binary" and node[1] in CALCULATIONS:
        term = _node_term(node[3])
        if term is None:
            return None
        reversed_terms.append((node[1], term))
        node = node[2]
    first = _node_term(node)
    if first is None:
        return None
    return (("", first), *reversed(reversed_terms))


def calculation_tree(choice: CalculationChoice):
    if choice.formula:
        return parse_formula(choice.formula).tree
    tree = None
    for operator, term in choice.terms:
        node = parse_formula(term_source(term)).tree
        tree = node if tree is None else ("binary", operator, tree, node)
    return tree


ZERO = ("literal", Decimal(0))


def _is_value(node) -> bool:
    return node[0] == "reference" or (node[0] == "call" and node[1] in VALUE_FUNCTIONS)


def _blank_to_zero(node):
    """単独の値は、空欄のまま比較すると判定されないため0に置き換える（四則演算では0になる）。"""
    return ("call", "COALESCE", (node, ZERO)) if _is_value(node) else node


def _without_zero(node):
    wrapped = node[0] == "call" and node[1] == "COALESCE" and len(node[2]) == 2 and node[2][1] == ZERO
    return node[2][0] if wrapped and _is_value(node[2][0]) else node


def build_calculation(choice: CalculationChoice) -> str:
    tree = calculation_tree(choice)
    convert = _blank_to_zero if choice.blank_as_zero else (lambda node: node)
    limits = [
        ("binary", operator, convert(tree), convert(parse_formula(term_source(term)).tree))
        for operator, term in ((">=", choice.minimum), ("<=", choice.maximum))
        if term is not None
    ]
    condition = limits[0] if len(limits) == 1 else ("call", "AND", tuple(limits))
    if not choice.blank_as_zero:
        blanks = [("call", "ISBLANK", (node,)) for node in value_nodes(condition)]
        condition = ("call", "OR", (*blanks, condition))
    if choice.required:
        target = ("reference", choice.target)
        condition = ("call", "AND", (("call", "NOT", (("call", "ISBLANK", (target,)),)), condition))
    return to_source(condition)


def _parse_calculation(
    expression: str, target: str, own_tables: frozenset[str]
) -> CalculationChoice | None:
    try:
        tree = parse_formula(expression).tree
    except FormulaError:
        return None
    not_blank = ("call", "NOT", (("call", "ISBLANK", (("reference", target),)),))
    required = tree[0] == "call" and tree[1] == "AND" and len(tree[2]) == 2 and tree[2][0] == not_blank
    if required:
        tree = tree[2][1]
    blank_as_zero = True
    if tree[0] == "call" and tree[1] == "OR" and len(tree[2]) >= 2:
        *blanks, tree = tree[2]
        if blanks != [("call", "ISBLANK", (node,)) for node in value_nodes(tree)]:
            return None
        blank_as_zero = False
    limits = list(tree[2]) if tree[0] == "call" and tree[1] == "AND" else [tree]
    if any(node[0] != "binary" for node in limits):
        return None
    if blank_as_zero:
        limits = [(node[0], node[1], _without_zero(node[2]), _without_zero(node[3])) for node in limits]
    if [node[1] for node in limits] not in ([">="], ["<="], [">=", "<="]):
        return None
    calculation = limits[0][2]
    if any(node[2] != calculation for node in limits) or target not in used_columns(calculation, own_tables):
        return None
    terms = {node[1]: _node_term(node[3]) for node in limits}
    if None in terms.values() or calculation[0] == "binary" and calculation[1] in COMPARISONS:
        return None
    chain = _node_terms(calculation)
    return CalculationChoice(
        target=target,
        terms=chain or (),
        formula="" if chain else to_source(calculation),
        minimum=terms.get(">="),
        maximum=terms.get("<="),
        blank_as_zero=blank_as_zero,
        required=required,
    )


def _describe_term(term: Term, labels: Labels) -> str:
    if term.kind == "column":
        return f"「{labels.columns.get(term.value, term.value)}」"
    if term.kind == "lookup":
        table = labels.tables.get(term.table, term.table)
        return f"{table}の「{labels.table_columns.get((term.table, term.result), term.result)}」"
    if term.kind == "asof":
        def name(column: str) -> str:
            return labels.table_columns.get((term.table, column), column)

        notes = [f"「{labels.columns.get(term.basis, term.basis)}」の時点"]
        notes += [f"{name(column)}が「{value}」" for column, kind, value in term.conditions if kind == "value"]
        return f"{labels.tables.get(term.table, term.table)}の「{name(term.result)}」（{'、'.join(notes)}）"
    if term.kind in {"sum", "count"}:
        def column_label(name: str) -> str:
            return labels.table_columns.get((term.table, name), name)

        table = labels.tables.get(term.table, term.table)
        text = f"{table}の「{column_label(term.result)}」の合計" if term.kind == "sum" else f"{table}の件数"
        matches = [
            f"{column_label(column)}が同じ"
            if kind == "column" and column_label(column) == labels.columns.get(value, value)
            else f"{column_label(column)}が「{labels.columns.get(value, value) if kind == 'column' else value}」"
            for column, kind, value in term.conditions
        ]
        return f"{text}（{'、'.join(matches)}）" if matches else text
    return term.value


def _describe_calculation(choice: CalculationChoice, labels: Labels) -> str:
    if choice.formula:
        calculation = f"計算結果 {choice.formula} "
        for name, label in labels.columns.items():
            calculation = calculation.replace(f"[{name}]", f"「{label}」")
    else:
        calculation = ""
        for index, (operator, term) in enumerate(choice.terms):
            text = _describe_term(term, labels)
            if index == 0:
                calculation = text
            else:
                # 上から順に計算するため、掛け算・割り算の前の足し算・引き算を括弧で囲む。
                if operator in "*/" and any(item in "+-" for item, _ in choice.terms[1:index]):
                    calculation = f"（{calculation}）"
                calculation += f"{CALCULATIONS[operator]}{text}"
        calculation = f"{calculation} の計算結果"
    parts = []
    if choice.minimum:
        parts.append(f"{_describe_term(choice.minimum, labels)}以上")
    if choice.maximum:
        parts.append(f"{_describe_term(choice.maximum, labels)}以下")
    sentence = f"{calculation}は{'、'.join(parts)}"
    if choice.required:
        sentence = f"「{labels.columns.get(choice.target, choice.target)}」は空欄以外、{sentence}"
    return sentence


def _term_from(value: Any) -> Term | None:
    if not isinstance(value, dict):
        return None
    fields = {
        name: str(value.get(name) or "").strip()
        for name in ("kind", "value", "table", "key", "reference", "result", "basis")
    }
    if fields["kind"] not in {"column", "lookup", "asof", "number", "sum", "count"}:
        return None
    conditions = []
    if fields["kind"] in {"sum", "count", "asof"}:
        items = value.get("conditions")
        limit = MAX_ASOF_CONDITIONS if fields["kind"] == "asof" else MAX_AGGREGATE_CONDITIONS
        for item in (items if isinstance(items, list) else [])[: limit + 1]:
            item = item if isinstance(item, dict) else {}
            conditions.append(tuple(str(item.get(name) or "").strip() for name in ("column", "kind", "value")))
    return Term(**fields, conditions=tuple(conditions))


def _json(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def submitted_calculation(form: dict[str, Any]) -> dict[str, Any]:
    """再表示のため、送信されたJSONを画面の形へ戻す。"""
    terms = _json(form.get("terms"))
    return {
        "terms": terms if isinstance(terms, list) else [],
        "limit_min": _json(form.get("limit_min")),
        "limit_max": _json(form.get("limit_max")),
    }


def calculation_from_form(form: dict[str, Any], target: str) -> CalculationChoice:
    values = submitted_calculation(form)
    terms = []
    for index, item in enumerate(values["terms"][: MAX_TERMS + 1]):
        operator = str(item.get("operator") or "") if isinstance(item, dict) else ""
        terms.append((operator if index else "", _term_from(item) or Term("")))
    text_mode = form.get("calc_mode") == "text"
    return CalculationChoice(
        target=target,
        terms=() if text_mode else tuple(terms),
        formula=str(form.get("calc_formula") or "").strip() if text_mode else "",
        minimum=_term_from(values["limit_min"]),
        maximum=_term_from(values["limit_max"]),
        blank_as_zero=str(form.get("blank_as_zero") or "") in {"on", "true"},
        required=str(form.get("required_value") or "") in {"on", "true"},
    )


def referenced_tables(choice: RuleChoice | CalculationChoice) -> set[str]:
    if isinstance(choice, RuleChoice):
        return {choice.lookup_table} if choice.kind == "lookup" else set()
    terms = [term for _, term in choice.terms] + [choice.minimum, choice.maximum]
    return {term.table for term in terms if term is not None and term.table}
