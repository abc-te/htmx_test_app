import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.services.formula_engine import (
    FormulaError,
    check_condition,
    evaluate_formula,
    is_condition,
    lookup_specs,
    parse_formula,
)
from app.services.formula_engine import LookupResolver, asof_specs, group_key, is_blank
from app.services.period_versions import Revision, as_of, to_date

CASES = json.loads((Path(__file__).parent / "formula_cases.json").read_text(encoding="utf-8"))
CONVERTERS = {"number": Decimal, "integer": int, "date": date.fromisoformat, "text": str}


def period_lookup(payload):
    """画面へ渡す形の版から、サーバーと同じ選び方で値を返す。"""
    def resolve(spec, values):
        key = [values.get(name) for name in spec.references]
        if any(is_blank(value) for value in key):
            return None
        rows = payload[spec.payload_name].get(json.dumps(group_key(key), ensure_ascii=False, separators=(",", ":")), [])
        found = as_of(
            [Revision(to_date(start), to_date(end), value) for start, end, value in rows], to_date(values.get(spec.basis))
        )
        return found.value if found else None

    return LookupResolver(None, resolve)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["formula"])
def test_shared_formula_cases(case):
    types = case.get("types", {})
    values = {
        name: CONVERTERS[types[name]](value) if value != "" else None
        for name, value in case.get("values", {}).items()
    }
    lookup = period_lookup(case["lookups"]) if "lookups" in case else None
    if case.get("error"):
        with pytest.raises(FormulaError):
            evaluate_formula(case["formula"], values, lookup)
        return
    result = evaluate_formula(case["formula"], values, lookup)
    expected = case["expected"]
    if isinstance(expected, float):
        expected = Decimal(str(expected))
    assert result == expected and isinstance(result, bool) == isinstance(expected, bool)


def test_condition_detection_and_unknown_result():
    assert is_condition(parse_formula("[a] >= 1"))
    assert is_condition(parse_formula("IF([a] = 1, [b] > 0, ISBLANK([b]))"))
    assert not is_condition(parse_formula("[a] + 1"))
    assert check_condition(parse_formula("[a] >= 1"), {"a": None}) is True
    assert check_condition(parse_formula("[a] >= 1"), {"a": 0}) is False


@pytest.mark.parametrize("source", ['"\\q"', "(" * 1500 + "1" + ")" * 400, "1" * 8193])
def test_malformed_formulas_raise_formula_error(source):
    with pytest.raises(FormulaError):
        parse_formula(source)


def test_out_of_range_results_raise_formula_error():
    with pytest.raises(FormulaError):
        evaluate_formula("ROUND([a], 10)", {"a": Decimal("1e30")})


def test_formula_arithmetic_text_condition_and_references():
    values = {"unit_price": 125, "quantity": 4, "code": "P-01", "name": "ポンプ"}

    amount = parse_formula("ROUND([unit_price] * [quantity] * 1.1, 0)")
    assert amount.references == {"unit_price", "quantity"}
    assert evaluate_formula(amount, values) == Decimal("550")
    assert evaluate_formula('CONCAT([code], "：", [name])', values) == "P-01：ポンプ"
    assert evaluate_formula('IF([quantity] >= 4, "多い", "少ない")', values) == "多い"
    assert evaluate_formula("COALESCE([missing], [name])", values) == "ポンプ"


def test_formula_rejects_unsafe_or_invalid_expression():
    with pytest.raises(FormulaError):
        parse_formula('__import__("os")')
    with pytest.raises(FormulaError):
        evaluate_formula("[quantity] / 0", {"quantity": 1})


def test_lookup_formula_uses_controlled_resolver():
    formula = parse_formula('LOOKUP("m_departments", "code", [department_code], "name")')
    assert lookup_specs(formula)[0].local_reference == "department_code"

    calls = []

    def resolver(table, key_column, value, result_column):
        calls.append((table, key_column, value, result_column))
        return {"DEP-100": "製造本部"}.get(value)

    assert evaluate_formula(formula, {"department_code": "DEP-100"}, resolver) == "製造本部"
    assert calls == [("m_departments", "code", "DEP-100", "name")]

    with pytest.raises(FormulaError):
        lookup_specs('LOOKUP("m_departments", "code", "DEP-100", "name")')


def test_parsed_formula_is_reused_but_results_are_not():
    source = 'IF([qty] >= 10, "多い", IF([qty] >= 5, "普通", "少ない"))'
    assert parse_formula(source) is parse_formula(source)
    assert [evaluate_formula(source, {"qty": Decimal(value)}) for value in (12, 7, 1, 12)] == [
        "多い", "普通", "少ない", "多い",
    ]
    for _ in range(2):
        with pytest.raises(FormulaError):
            parse_formula("IF([qty] >= 10,")
    for size in range(600):
        assert evaluate_formula(f"[qty] + {size}", {"qty": Decimal(1)}) == size + 1
    assert evaluate_formula(source, {"qty": Decimal(7)}) == "普通"


def test_parsed_formula_cannot_be_changed_by_callers():
    def check(node):
        assert isinstance(node, tuple)
        for item in node:
            if isinstance(item, (tuple, list, dict, set)):
                check(item)

    check(parse_formula('IF(AND([a] = 1, NOT(ISBLANK([b]))), LOOKUP("t", "k", [a], "v"), -[b] * 2)').tree)


def nested(depth):
    return "IF([a] = 1, 1, " * depth + "0" + ")" * depth


def test_long_formulas_are_accepted_up_to_the_limits():
    assert evaluate_formula(nested(64), {"a": Decimal(2)}) == 0
    assert evaluate_formula(" + ".join(["[a]"] * 250), {"a": Decimal(1)}) == 250
    source = "AND(" + ", ".join(f"[a] >= {number}" for number in range(500)) + ")"
    assert 4000 < len(source) < 8192
    assert evaluate_formula(source, {"a": Decimal(500)}) is True
    for text, message in (
        (nested(65), "入れ子は64段"), (" + ".join(["[a]"] * 251), "計算が続きすぎ"), ("(" * 65 + "1" + ")" * 65, "入れ子は64段"),
        ("1 + " * 2100 + "1", "8192文字"), (",".join(["1"] * 3000), "長すぎ"),
    ):
        with pytest.raises(FormulaError, match=message):
            parse_formula(text)


def test_errors_in_multiline_formulas_show_the_line():
    for text, line in (
        ("IF([a] = 1,\n  2,\n  [b] >)", 3), ("\nAND([a] = 1,\n  UNKNOWN([b]))", 3), ("[a]\n+ ?", 2), ("IF([a] = 1,\n 1", 2),
    ):
        with pytest.raises(FormulaError, match=f"{line}行目付近"):
            parse_formula(text)
    with pytest.raises(FormulaError) as error:
        parse_formula("[a] >")
    assert "行目" not in str(error.value)


@pytest.mark.parametrize(
    "source",
    ['LOOKUPASOF("t", "v", [d])', 'LOOKUPASOF("t", "v", "2026-01-01", "k", [k])', 'LOOKUPASOF("t", "v", [d], "k")',
     'LOOKUPASOF("t", [v], [d], "k", [k])', 'LOOKUPASOF("t", "v", [d], "k", 1 + 1)', 'LOOKUPASOF("t", "v", [d], "k", "")',
     'LOOKUPASOF("t", "v", [d]' + ', "k", [k]' * 7 + ")"],
)
def test_invalid_period_lookups(source):
    with pytest.raises(FormulaError, match="LOOKUPASOF"):
        asof_specs(source)
