from decimal import Decimal

import pytest

from app.services.formula_engine import FormulaError, evaluate_formula, lookup_specs, parse_formula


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
