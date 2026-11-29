import json

import pytest
from sqlalchemy import select, text

from app.database import SessionLocal
from app.models.data_permission import DataPermission
from app.models.input_rule import InputRule
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.user import User
from app.services.formula_engine import evaluate_formula, is_condition, parse_formula
from app.services.rule_builder import (
    CalculationChoice,
    Labels,
    Term,
    build_calculation,
    calculation_tree,
    describe,
    parse_choice,
    to_source,
)
from conftest import login
from test_input_rules import set_status

PRICE = Term("lookup", table="t_items", key="code", reference="item", result="price")
QTY = Term("column", "qty")
LABELS = Labels(
    {"qty": "数量", "fee": "手数料"}, {"t_items": "品目マスタ"}, {("t_items", "price"): "単価"}
)


def number(value):
    return Term("number", value)


CHOICES = [
    (
        CalculationChoice("qty", (("", QTY), ("*", PRICE)), minimum=number("0"), maximum=number("1000000")),
        "「数量」×品目マスタの「単価」 の計算結果は0以上、1000000以下",
    ),
    (
        CalculationChoice(
            "qty", (("", QTY), ("+", Term("column", "fee")), ("*", number("1.1"))),
            maximum=PRICE, blank_as_zero=True, required=True,
        ),
        "「数量」は空欄以外、（「数量」＋「手数料」）×1.1 の計算結果は品目マスタの「単価」以下",
    ),
    (
        CalculationChoice("qty", (("", QTY),), minimum=number("1"), maximum=PRICE, blank_as_zero=True),
        "「数量」 の計算結果は1以上、品目マスタの「単価」以下",
    ),
    (
        CalculationChoice("qty", (("", QTY), ("-", number("-5")), ("/", number("2"))), minimum=Term("column", "fee")),
        "（「数量」－-5）÷2 の計算結果は「手数料」以上",
    ),
    (
        CalculationChoice("qty", formula="ROUND([qty] * 1.1, 0) + [fee] * [fee]", maximum=number("10")),
        "計算結果 ROUND(「数量」 * 1.1, 0) + 「手数料」 * 「手数料」 は10以下",
    ),
]


@pytest.mark.parametrize(("choice", "sentence"), CHOICES)
def test_calculation_choices_round_trip(choice, sentence):
    expression = build_calculation(choice)
    assert is_condition(parse_formula(expression))
    assert parse_choice(expression, "qty") == choice
    assert describe(choice, LABELS, "number") == sentence


def test_terms_are_calculated_from_top_to_bottom():
    choice = CalculationChoice("qty", (("", QTY), ("+", number("2")), ("*", number("3"))))
    assert to_source(calculation_tree(choice)) == "([qty] + 2) * 3"
    assert evaluate_formula(to_source(calculation_tree(choice)), {"qty": 1}) == 9


@pytest.mark.parametrize(
    "source", ["1 - (2 - 3)", "8 / (4 / 2)", "-(1 + 2) * 3", "(1 + 2) * (3 - 4)", "1 + 2 * 3 - 4 / 2", "IF(1 = 1, 2, 3) + 1"]
)
def test_source_keeps_calculation_order(source):
    rendered = to_source(parse_formula(source).tree)
    assert evaluate_formula(rendered, {}) == evaluate_formula(source, {})


# ---- 登録から保存まで

@pytest.fixture
def sheets(client):
    with SessionLocal() as db:
        for name in ("t_orders", "t_items"):
            db.execute(text(f"DROP TABLE IF EXISTS {name}"))
        db.execute(text("CREATE TABLE t_items (id INTEGER PRIMARY KEY, code VARCHAR(20), price NUMERIC(10,2), cap NUMERIC(10,2))"))
        db.execute(text("CREATE UNIQUE INDEX uq_t_items_code ON t_items (code)"))
        db.execute(text("INSERT INTO t_items VALUES (1, 'A', 100, 500), (2, 'B', 2.5, 100)"))
        db.execute(text("CREATE TABLE t_orders (id INTEGER PRIMARY KEY, item VARCHAR(20), qty INTEGER, note VARCHAR(20), version INTEGER DEFAULT 1)"))
        db.execute(text("INSERT INTO t_orders VALUES (1, 'A', 3, 'x', 1), (2, 'A', 99, 'y', 1)"))
        ids = {}
        for name, columns in (
            ("t_items", {"id": "bigint", "code": "varchar", "price": "numeric", "cap": "numeric"}),
            ("t_orders", {"id": "bigint", "item": "varchar", "qty": "integer", "note": "varchar"}),
        ):
            table = ManagedTable(
                schema_name="public", physical_table_name=name,
                logical_table_name={"t_items": "品目マスタ", "t_orders": "注文"}[name],
                status="approved", is_active=True, version=1,
            )
            db.add(table)
            db.flush()
            ids[name] = table.id
            for column, data_type in columns.items():
                row = ManagedColumn(
                    table_id=table.id, physical_column_name=column, logical_column_name=column, data_type=data_type,
                    is_primary_key=column == "id", is_unique=column in {"id", "code"}, is_active=True, version=1,
                )
                db.add(row)
                db.flush()
                ids[f"{name}.{column}"] = row.id
        db.commit()
    yield ids
    with SessionLocal() as db:
        for name in ("t_orders", "t_items"):
            db.execute(text(f"DROP TABLE {name}"))
        db.commit()


LOOKUP_PRICE = {"kind": "lookup", "reference": "item", "table": "t_items", "key": "code", "result": "price"}
TERMS = [{"kind": "column", "value": "qty"}, {"operator": "*", **LOOKUP_PRICE}]


def form(sheets, **values):
    data = {
        "target_column_id": sheets["t_orders.qty"], "kind": "calculate", "calc_mode": "terms", "terms": TERMS,
        "limit_min": {"kind": "number", "value": "100"}, "limit_max": {"kind": "number", "value": "1000"},
    } | values
    return {key: json.dumps(value) if isinstance(value, (list, dict)) else value for key, value in data.items()}


def post(client, headers, sheets, **values):
    return client.post(f"/tables/{sheets['t_orders']}/input-rules", headers=headers, data=form(sheets, **values))


def latest():
    with SessionLocal() as db:
        return db.scalars(select(InputRule).order_by(InputRule.id.desc())).first()


def activate(client, headers, sheets, **values):
    response = post(client, headers, sheets, **values)
    assert response.status_code == 200, response.text
    rule = latest()
    result = set_status(client, headers, rule, "active", confirmed="true")
    assert result.status_code == 200
    return rule


def put(client, headers, sheets, values, version=1, row=1):
    return client.put(
        f"/api/data-editor/tables/{sheets['t_orders']}/rows", headers=headers,
        json={"key": {"id": row}, "version": version, "values": values},
    )


def validate(client, headers, sheets, *rows):
    return client.post(
        f"/api/data-editor/tables/{sheets['t_orders']}/validate", headers=headers, json={"rows": list(rows)}
    )


def test_calculation_with_other_sheet_is_enforced(client, sheets):
    headers, _ = login(client)
    rule = activate(client, headers, sheets)
    assert rule.message == "「qty」×品目マスタの「price」 の計算結果は100以上、1000以下にしてください。"

    rejected = put(client, headers, sheets, {"qty": 11})
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["fields"]["qty"] == rule.message + "（計算結果: 1100）"
    # 別の表の値を選ぶ列を変えても判定する。
    changed_item = put(client, headers, sheets, {"item": "B"})
    assert changed_item.status_code == 422
    assert "計算結果: 7.5" in changed_item.json()["detail"]["fields"]["qty"]
    assert put(client, headers, sheets, {"qty": 10}).status_code == 200
    # 既存の違反行でも、関係しない列は直せる。
    assert put(client, headers, sheets, {"note": "z"}, row=2).status_code == 200
    # 空欄や、別の表に見つからない値は判定しない。
    assert put(client, headers, sheets, {"qty": None}, version=2).status_code == 200
    assert put(client, headers, sheets, {"item": "なし", "qty": 5}, version=3).status_code == 200


def test_blank_can_be_calculated_as_zero(client, sheets):
    headers, _ = login(client)
    activate(client, headers, sheets, blank_as_zero="on")
    rejected = put(client, headers, sheets, {"qty": None})
    assert rejected.status_code == 422
    assert "計算結果: 0" in rejected.json()["detail"]["fields"]["qty"]


def test_single_value_and_missing_limit_are_judged_as_zero(client, sheets):
    headers, _ = login(client)
    activate(
        client, headers, sheets, terms=TERMS[:1], blank_as_zero="on", limit_min={"kind": "number", "value": "1"},
        limit_max=LOOKUP_PRICE,
    )
    assert put(client, headers, sheets, {"qty": None}).status_code == 422
    assert put(client, headers, sheets, {"item": "なし"}).status_code == 422
    assert put(client, headers, sheets, {"qty": 100}).status_code == 200


def test_limits_can_come_from_other_sheet(client, sheets):
    headers, _ = login(client)
    activate(client, headers, sheets, limit_min=None, limit_max=LOOKUP_PRICE | {"result": "cap"})
    assert put(client, headers, sheets, {"qty": 6}).status_code == 422
    assert put(client, headers, sheets, {"qty": 5}).status_code == 200


def test_written_formula_with_range(client, sheets):
    headers, _ = login(client)
    rule = activate(
        client, headers, sheets, calc_mode="text", limit_min=None,
        calc_formula='ROUND([qty] * LOOKUP("t_items", "code", [item], "price") * 1.1, 0) + 50',
    )
    rejected = put(client, headers, sheets, {"qty": 10})
    assert "計算結果: 1150" in rejected.json()["detail"]["fields"]["qty"]
    set_status(client, headers, latest(), "disabled")
    set_status(client, headers, latest(), "draft")
    edit = client.get(f"/tables/{sheets['t_orders']}/input-rules/{rule.id}/edit").text
    assert 'value="calculate" checked' in edit and 'value="text" checked' in edit
    assert "ROUND([qty] * LOOKUP(" in edit


def test_edit_form_restores_terms(client, sheets):
    headers, _ = login(client)
    post(client, headers, sheets)
    edit = client.get(f"/tables/{sheets['t_orders']}/input-rules/{latest().id}/edit").text
    state = json.loads(edit.split('id="rule-calculation">')[1].split("</script>")[0])
    assert [term["kind"] for term in state["terms"]] == ["column", "lookup"]
    assert state["terms"][1]["operator"] == "*" and state["terms"][1]["result"] == "price"
    assert state["limit_max"]["value"] == "1000"


def test_check_shows_calculation_results(client, sheets):
    headers, _ = login(client)
    post(client, headers, sheets)
    checked = client.post(f"/tables/{sheets['t_orders']}/input-rules/{latest().id}/check", headers=headers)
    assert "2行中 1行が違反" in checked.text
    assert "id=2（計算結果: 9900）" in checked.text


def test_csv_shows_calculation_errors(client, sheets):
    headers, _ = login(client)
    activate(client, headers, sheets)
    result = client.post(
        f"/api/data-editor/tables/{sheets['t_orders']}/import?dry_run=true", headers=headers,
        files={"file": ("a.csv", "id,item,qty,version\n1,A,50,1\n,B,50,\n", "text/csv")},
    ).json()
    assert [error["line"] for error in result["errors"]] == [2]
    assert "計算結果: 5000" in result["errors"][0]["fields"]["qty"]


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"terms": []}, "計算に使う値を追加"),
        ({"terms": "broken"}, "計算に使う値を追加"),
        ({"terms": [{"kind": "column", "value": "qty"}] * 9}, "8個まで"),
        ({"terms": [{"kind": "column", "value": "note"}]}, "1番目: 数値の列"),
        ({"terms": [{"kind": "column", "value": "unknown"}]}, "1番目: 列を選んでください"),
        ({"terms": TERMS[:1] + [{"operator": "^", "kind": "number", "value": "2"}]}, "2番目: 計算の種類"),
        ({"terms": TERMS[:1] + [{"operator": "/", "kind": "number", "value": "0"}]}, "0では割れません"),
        ({"terms": TERMS[:1] + [{"operator": "*", "kind": "number", "value": "1) OR (1=1"}]}, "数値を入力"),
        ({"terms": TERMS[:1] + [{"operator": "*", **LOOKUP_PRICE, "result": "code"}]}, "数値の列を選んで"),
        ({"terms": TERMS[:1] + [{"operator": "*", **LOOKUP_PRICE, "table": "x"}]}, "別の表を選んで"),
        ({"terms": TERMS[:1] + [{"operator": "*", **LOOKUP_PRICE, "key": "price"}]}, "一意制約"),
        ({"terms": [LOOKUP_PRICE | {"result": "cap"}]}, "計算に使っている列から"),
        ({"limit_min": None, "limit_max": None}, "下限か上限を指定"),
        ({"limit_min": {"kind": "number", "value": "5"}, "limit_max": {"kind": "number", "value": "4"}}, "上限は下限以上"),
        ({"limit_max": {"kind": "number", "value": "x"}}, "数値を入力"),
        ({"calc_mode": "text", "calc_formula": ""}, "数式を入力"),
        ({"calc_mode": "text", "calc_formula": "[qty] >= 1"}, "計算式だけを書いて"),
        ({"calc_mode": "text", "calc_formula": "1 + 1"}, "列を使った計算式"),
        ({"calc_mode": "text", "calc_formula": "[none] + [qty]"}, "存在する通常列だけ"),
    ],
)
def test_invalid_calculations_are_rejected(client, sheets, values, message):
    headers, _ = login(client)
    response = post(client, headers, sheets, **values)
    assert response.status_code == 400
    assert message in response.text
    assert latest() is None
    assert 'value="calculate" checked' in response.text


# ---- 入力中の判定と権限

def test_validate_reports_errors_without_saving(client, sheets):
    headers, _ = login(client)
    activate(client, headers, sheets)
    response = validate(
        client, headers, sheets,
        {"key": {"id": 1}, "values": {"qty": "50"}},
        {"key": {"id": 1}, "values": {"qty": "5"}},
        {"key": {"id": 1}, "values": {"qty": "abc"}},
        {"key": None, "values": {"item": "B"}},
        {"key": None, "values": {"item": "B", "qty": "1"}},
        {"key": {"id": 999}, "values": {"qty": "1"}},
    )
    assert response.status_code == 200
    rows = response.json()["rows"]
    assert "計算結果: 5000" in rows[0]["qty"]
    assert rows[1] == {}
    assert rows[2] == {"qty": "データ型が正しくありません。"}
    assert rows[3] == {}
    assert "計算結果: 2.5" in rows[4]["qty"]
    assert rows[5] == {}
    with SessionLocal() as db:
        assert db.execute(text("SELECT qty, version FROM t_orders WHERE id = 1")).one() == (3, 1)
        assert db.execute(text("SELECT count(*) FROM t_orders")).scalar() == 2
    assert client.get(f"/api/data-editor/tables/{sheets['t_orders']}").json()["has_rules"] is True


def grant(table_id, visible, editable=()):
    with SessionLocal() as db:
        viewer = db.scalar(select(User.id).where(User.login_id == "viewer"))
        db.add(DataPermission(
            user_id=viewer, table_id=table_id, can_view=True, can_edit=bool(editable),
            visible_columns=list(visible), editable_columns=list(editable),
        ))
        db.commit()


@pytest.mark.parametrize("target_visible", [None, ["id", "code"], ["id", "code", "price"]])
def test_calculation_result_is_hidden_without_permission(client, sheets, target_visible):
    headers, _ = login(client)
    rule = activate(client, headers, sheets)
    grant(sheets["t_orders"], [], ["qty"])
    if target_visible:
        grant(sheets["t_items"], target_visible)
    headers, _ = login(client, "viewer")
    saved = put(client, headers, sheets, {"qty": 50}).json()["detail"]["fields"]["qty"]
    checked = validate(client, headers, sheets, {"key": {"id": 1}, "values": {"qty": 50}}).json()["rows"][0]["qty"]
    expected = rule.message + ("（計算結果: 5000）" if target_visible and "price" in target_visible else "")
    assert saved == checked == expected


def test_validate_requires_edit_permission_and_csrf(client, sheets):
    grant(sheets["t_orders"], [])
    headers, _ = login(client, "viewer")
    row = {"key": {"id": 1}, "values": {"qty": 1}}
    assert validate(client, headers, sheets, row).status_code == 403
    assert validate(client, {}, sheets, row).status_code == 403
    headers, _ = login(client)
    assert validate(client, headers, sheets, *([row] * 201)).status_code == 422
    assert validate(client, headers, sheets, {"key": {"id": 1}, "values": {"version": 9}}).status_code == 400
