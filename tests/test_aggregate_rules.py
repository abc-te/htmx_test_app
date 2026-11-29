import json

import pytest
from sqlalchemy import select, text

from app.database import SessionLocal
from app.models.data_permission import DataPermission
from app.models.input_rule import InputRule
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.user import User
from app.services.formula_engine import FormulaError, aggregate_specs, evaluate_formula, parse_formula
from app.services.rule_builder import CalculationChoice, Labels, Term, build_calculation, describe, parse_choice
from conftest import login
from test_input_rules import get_rule, set_status

SUM = Term("sum", table="t_allocs", result="amount", conditions=(("budget", "column", "budget"), ("state", "value", "確定")))
COUNT = Term("count", table="t_allocs")


def test_aggregate_terms_round_trip():
    choice = CalculationChoice(
        "amount", (("", SUM), ("+", Term("column", "fee"))), minimum=COUNT,
        maximum=Term("lookup", table="t_budgets", key="code", reference="budget", result="cap"),
    )
    expression = build_calculation(choice)
    assert 'SUMIFS("t_allocs", "amount", "budget", [budget], "state", "確定")' in expression
    own = frozenset({"t_allocs"})
    assert parse_choice(expression, "amount", own) == choice
    # 集計する列は、この表自身を集計するときだけ対象列にできる。
    assert parse_choice(expression, "amount") is None
    labels = Labels(
        {"budget": "予算", "fee": "手数料"}, {"t_allocs": "配分", "t_budgets": "予算表"},
        {("t_allocs", "amount"): "金額", ("t_allocs", "budget"): "予算", ("t_allocs", "state"): "状態",
         ("t_budgets", "cap"): "上限"},
    )
    assert describe(choice, labels, "number") == (
        "配分の「金額」の合計（予算が同じ、状態が「確定」）＋「手数料」 の計算結果は配分の件数以上、予算表の「上限」以下"
    )


@pytest.mark.parametrize(
    "source",
    ['SUMIFS("t")', 'SUMIFS("t", [a])', 'SUMIFS("t", "x", "c")', 'COUNTIFS([a])', 'COUNTIFS("t", "c", 1 + 1)',
     'COUNTIFS("t", "a", 1, "b", 1, "c", 1, "d", 1)'],
)
def test_invalid_aggregates(source):
    with pytest.raises(FormulaError):
        aggregate_specs(source)


def test_aggregates_need_resolver():
    formula = parse_formula('SUMIFS("t", "x", "c", [a]) + COUNTIFS("t")')
    with pytest.raises(FormulaError):
        evaluate_formula(formula, {"a": 1})
    assert evaluate_formula(formula, {"a": 1}, None, lambda spec, values: 10 if spec.sum_column else 2) == 12


# ---- 登録から保存まで

@pytest.fixture
def sheets(client):
    schema = {
        "t_budgets": ("予算表", {"id": "bigint", "code": "varchar", "cap": "numeric"}),
        "t_allocs": ("配分", {"id": "bigint", "budget": "varchar", "state": "varchar", "amount": "numeric"}),
    }
    with SessionLocal() as db:
        for name in schema:
            db.execute(text(f"DROP TABLE IF EXISTS {name}"))
        db.execute(text("CREATE TABLE t_budgets (id INTEGER PRIMARY KEY, code VARCHAR(20), cap NUMERIC(12,2), version INTEGER DEFAULT 1)"))
        db.execute(text("CREATE UNIQUE INDEX uq_t_budgets_code ON t_budgets (code)"))
        db.execute(text("INSERT INTO t_budgets VALUES (1, 'B1', 100, 1), (2, 'B2', 50, 1)"))
        db.execute(text("CREATE TABLE t_allocs (id INTEGER PRIMARY KEY, budget VARCHAR(20), state VARCHAR(10), amount NUMERIC(12,2), version INTEGER DEFAULT 1)"))
        db.execute(text("INSERT INTO t_allocs VALUES (1,'B1','確定',60,1), (2,'B1','案',30,1), (3,'B2','確定',40,1)"))
        ids = {}
        for name, (label, columns) in schema.items():
            table = ManagedTable(
                schema_name="public", physical_table_name=name, logical_table_name=label,
                status="approved", is_active=True, version=1,
            )
            db.add(table)
            db.flush()
            ids[name] = table.id
            for column, data_type in columns.items():
                row = ManagedColumn(
                    table_id=table.id, physical_column_name=column, logical_column_name=column, data_type=data_type,
                    is_primary_key=column == "id", is_unique=column in {"id", "code"}, is_active=True, version=1,
                    is_foreign_key=column == "budget", foreign_table_name="t_budgets" if column == "budget" else None,
                    foreign_column_name="code" if column == "budget" else None,
                )
                db.add(row)
                db.flush()
                ids[f"{name}.{column}"] = row.id
        db.commit()
    yield ids
    with SessionLocal() as db:
        for name in schema:
            db.execute(text(f"DROP TABLE {name}"))
        db.commit()


TOTAL = {"kind": "sum", "table": "t_allocs", "result": "amount",
         "conditions": [{"column": "budget", "kind": "column", "value": "budget"}]}
CAP = {"kind": "lookup", "reference": "budget", "table": "t_budgets", "key": "code", "result": "cap"}


def post(client, headers, sheets, table="t_allocs", column="amount", terms=(TOTAL,), low=None, high=CAP, **values):
    data = {
        "target_column_id": sheets[f"{table}.{column}"], "kind": "calculate", "calc_mode": "terms",
        "terms": json.dumps(list(terms)), "limit_min": json.dumps(low), "limit_max": json.dumps(high),
    } | values
    return client.post(f"/tables/{sheets[table]}/input-rules", headers=headers, data=data)


def latest():
    with SessionLocal() as db:
        return db.scalars(select(InputRule).order_by(InputRule.id.desc())).first()


def activate(client, headers, sheets, **values):
    response = post(client, headers, sheets, **values)
    assert response.status_code == 200, response.text[response.text.find("field-error"):][:300]
    rule = latest()
    assert set_status(client, headers, rule, "active", confirmed="true").status_code == 200
    assert get_rule(rule.id).status == "active"
    return rule


def put(client, headers, sheets, row, values, version=1, table="t_allocs"):
    return client.put(
        f"/api/data-editor/tables/{sheets[table]}/rows", headers=headers,
        json={"key": {"id": row}, "version": version, "values": values},
    )


def create(client, headers, sheets, **values):
    return client.post(
        f"/api/data-editor/tables/{sheets['t_allocs']}/rows", headers=headers, json={"values": values}
    )


def test_own_table_total_is_limited_including_the_edited_row(client, sheets):
    headers, _ = login(client)
    rule = activate(client, headers, sheets)
    assert rule.message == "配分の「amount」の合計（budgetが同じ） の計算結果は予算表の「cap」以下にしてください。"

    rejected = create(client, headers, sheets, budget="B1", state="案", amount="10.01")
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["fields"]["amount"].endswith("（計算結果: 100.01）")
    assert create(client, headers, sheets, budget="B1", state="案", amount="10").status_code == 200
    # 金額、集計の単位のどちらを変えても判定する。
    assert put(client, headers, sheets, 2, {"amount": 31}).status_code == 422
    moved = put(client, headers, sheets, 2, {"budget": "B2"})
    assert moved.status_code == 422 and "計算結果: 70" in moved.json()["detail"]["fields"]["amount"]
    assert put(client, headers, sheets, 2, {"amount": 20}).status_code == 200
    assert put(client, headers, sheets, 3, {"amount": 50}).status_code == 200
    # 集計に関係しない列の変更や、単位が空欄の行は判定しない。
    assert put(client, headers, sheets, 3, {"state": "案"}, version=2).status_code == 200
    assert create(client, headers, sheets, state="案", amount="999").status_code == 200


def test_parent_table_can_check_total_of_children(client, sheets):
    headers, _ = login(client)
    total = TOTAL | {"conditions": [{"column": "budget", "kind": "column", "value": "code"}]}
    activate(
        client, headers, sheets, table="t_budgets", column="cap",
        terms=({"kind": "column", "value": "cap"}, {"operator": "-", **total}),
        low={"kind": "number", "value": "0"}, high=None,
    )
    rejected = put(client, headers, sheets, 1, {"cap": 89}, table="t_budgets")
    assert rejected.status_code == 422
    assert "計算結果: -1" in rejected.json()["detail"]["fields"]["cap"]
    assert put(client, headers, sheets, 1, {"cap": 90}, table="t_budgets").status_code == 200


def test_fixed_conditions_counts_and_whole_table(client, sheets):
    headers, _ = login(client)
    fixed = {"kind": "sum", "table": "t_allocs", "result": "amount",
             "conditions": TOTAL["conditions"] + [{"column": "state", "kind": "value", "value": "確定"}]}
    activate(client, headers, sheets, terms=(fixed,), high={"kind": "number", "value": "60"})
    assert put(client, headers, sheets, 2, {"amount": 500}).status_code == 200  # 「案」は対象外
    assert put(client, headers, sheets, 2, {"state": "確定"}, version=2).status_code == 422

    count = {"kind": "count", "table": "t_allocs", "conditions": TOTAL["conditions"]}
    activate(client, headers, sheets, column="budget", terms=(count,), high={"kind": "number", "value": "2"})
    rejected = create(client, headers, sheets, budget="B1", state="案", amount="1")
    assert "計算結果: 3" in rejected.json()["detail"]["fields"]["budget"]
    assert create(client, headers, sheets, budget="B2", state="案", amount="1").status_code == 200

    activate(client, headers, sheets, terms=({"kind": "sum", "table": "t_allocs", "result": "amount"},),
             high={"kind": "number", "value": "700"})
    assert create(client, headers, sheets, state="案", amount="200").status_code == 422


def test_csv_judges_totals_after_all_rows(client, sheets):
    headers, _ = login(client)
    activate(client, headers, sheets)

    def send(content):
        return client.post(
            f"/api/data-editor/tables/{sheets['t_allocs']}/import?dry_run=true", headers=headers,
            files={"file": ("a.csv", "id,budget,state,amount,version\n" + content, "text/csv")},
        ).json()

    # 先に増やす行があっても、全行を反映した合計で判定する。
    assert send(",B1,案,50,\n1,B1,確定,20,1\n")["errors"] == []
    assert [error["line"] for error in send(",B1,案,6,\n,B1,案,5,\n")["errors"]] == [2, 3]


def validate(client, headers, sheets, *rows):
    return client.post(
        f"/api/data-editor/tables/{sheets['t_allocs']}/validate", headers=headers, json={"rows": list(rows)}
    ).json()["rows"]


def test_validate_includes_unsaved_rows(client, sheets):
    headers, _ = login(client)
    activate(client, headers, sheets)
    rows = validate(client, headers, sheets, {"key": {"id": 1}, "values": {"amount": "70"}})
    assert rows == [{}]
    rows = validate(client, headers, sheets, {"key": {"id": 1}, "values": {"amount": "70.5"}})
    assert "計算結果: 100.5" in rows[0]["amount"]
    # 同時に入力した行を合わせて判定する。
    rows = validate(
        client, headers, sheets,
        {"key": {"id": 1}, "values": {"amount": "20"}},
        {"key": None, "values": {"budget": "B1", "amount": "50"}},
        {"key": {"id": 3}, "values": {"budget": "B1"}},
    )
    assert "計算結果: 140" in rows[1]["amount"] and "計算結果: 140" in rows[2]["amount"]
    with SessionLocal() as db:
        assert db.execute(text("SELECT count(*), sum(amount) FROM t_allocs")).one() == (3, 130)


def test_check_and_edit_form(client, sheets):
    headers, _ = login(client)
    post(client, headers, sheets, high={"kind": "number", "value": "50"})
    rule = latest()
    checked = client.post(f"/tables/{sheets['t_allocs']}/input-rules/{rule.id}/check", headers=headers)
    assert "3行中 2行が違反" in checked.text and "id=1（計算結果: 90）" in checked.text
    edit = client.get(f"/tables/{sheets['t_allocs']}/input-rules/{rule.id}/edit").text
    state = json.loads(edit.split('id="rule-calculation">')[1].split("</script>")[0])
    assert state["terms"][0]["kind"] == "sum"
    assert state["terms"][0]["conditions"] == TOTAL["conditions"]
    options = json.loads(edit.split('id="rule-options">')[1].split("</script>")[0])
    assert options["own_table"] == "t_allocs"
    budget = next(c for t in options["tables"] if t["name"] == "t_allocs" for c in t["columns"] if c["name"] == "budget")
    assert (budget["foreign_table"], budget["foreign_column"]) == ("t_budgets", "code")


def test_written_formula_with_aggregate(client, sheets):
    headers, _ = login(client)
    activate(
        client, headers, sheets, calc_mode="text", high={"kind": "number", "value": "100"},
        calc_formula='ROUND(SUMIFS("t_allocs", "amount", "budget", [budget]) * 1.1, 0)',
    )
    rejected = put(client, headers, sheets, 2, {"amount": 32})
    assert "計算結果: 101" in rejected.json()["detail"]["fields"]["amount"]


@pytest.mark.parametrize(
    ("term", "message"),
    [
        ({"table": "missing"}, "集計する表を選んで"),
        ({"result": ""}, "合計する列を選んで"),
        ({"result": "state"}, "合計できるのは数値の列だけ"),
        ({"conditions": [{"column": "x", "kind": "column", "value": "budget"}]}, "条件の列を選んで"),
        ({"conditions": [{"column": "budget", "kind": "column", "value": "x"}]}, "この表の列を選んで"),
        ({"conditions": [{"column": "budget", "kind": "value", "value": ""}]}, "条件の値を指定"),
        ({"conditions": [{"column": "budget", "kind": "other", "value": "x"}]}, "条件の値を指定"),
        ({"conditions": [{"column": "budget", "kind": "column", "value": "amount"}]}, "種類が異なります"),
        ({"conditions": [{"column": "amount", "kind": "value", "value": "abc"}]}, "列の種類に合っていません"),
        ({"conditions": TOTAL["conditions"] * 4}, "3個まで"),
    ],
)
def test_invalid_aggregate_terms_are_rejected(client, sheets, term, message):
    headers, _ = login(client)
    column = "budget" if term.get("result") == "state" else "amount"
    response = post(client, headers, sheets, column=column, terms=(TOTAL | term,))
    assert response.status_code == 400
    assert message in response.text
    assert latest() is None


def test_quotes_in_condition_values_are_escaped(client, sheets):
    headers, _ = login(client)
    value = 'a"),[id]\\"'
    term = TOTAL | {"conditions": TOTAL["conditions"] + [{"column": "state", "kind": "value", "value": value}]}
    assert post(client, headers, sheets, terms=(term,)).status_code == 200
    spec = aggregate_specs(latest().expression)[0]
    assert spec.conditions[1] == ("state", ("literal", value))


def test_aggregates_are_rejected_in_calculated_columns(client, sheets):
    headers, _ = login(client)
    response = client.post(
        f"/tables/{sheets['t_allocs']}/columns", headers=headers,
        data={"physical_column_name": "total", "logical_column_name": "合計", "data_type": "numeric",
              "column_kind": "calculated", "calculation_formula": 'SUMIFS("t_allocs", "amount")'},
    )
    assert response.status_code == 400
    assert "入力ルールでだけ使えます" in response.text


def test_column_used_by_aggregate_cannot_be_renamed(client, sheets):
    headers, _ = login(client)
    activate(client, headers, sheets)
    response = client.put(
        f"/tables/{sheets['t_allocs']}/columns/{sheets['t_allocs.amount']}", headers=headers,
        data={"physical_column_name": "amount2", "logical_column_name": "a", "data_type": "numeric", "version": 1},
    )
    assert response.status_code == 400 and "入力ルールで使用中です" in response.text


@pytest.mark.parametrize(("visible", "shown"), [([], True), (["id", "budget", "state"], False)])
def test_total_is_hidden_without_permission(client, sheets, visible, shown):
    headers, _ = login(client)
    activate(client, headers, sheets, high={"kind": "number", "value": "95"})
    with SessionLocal() as db:
        viewer = db.scalar(select(User.id).where(User.login_id == "viewer"))
        db.add(DataPermission(
            user_id=viewer, table_id=sheets["t_allocs"], can_view=True, can_edit=True,
            visible_columns=visible, editable_columns=["budget", "state"],
        ))
        db.commit()
    headers, _ = login(client, "viewer")
    response = put(client, headers, sheets, 3, {"budget": "B1"})
    assert response.status_code == 422
    assert ("（計算結果: " in response.text) is shown
