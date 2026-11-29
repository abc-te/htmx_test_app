import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, text, update

from app import sample_data
from app.database import SessionLocal
from app.models.audit_log import AuditLog
from app.models.data_permission import DataPermission
from app.models.input_rule import InputRule
from app.models.input_rule_violation import InputRuleViolation
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.managed_table_period import ManagedTablePeriod
from app.models.user import User
from app.services.data_editor_service import DataEditorService
from app.services.input_rule_service import InputRuleService
from app.services.rule_builder import (
    CalculationChoice, Labels, RuleChoice, Term, build_calculation, build_expression, describe, form_values, parse_choice,
)
from conftest import login
from test_sample_data import sample, table_id  # noqa: F401

pytestmark = pytest.mark.usefixtures("sample")
REVISIONS, ACTUALS = "smp_unit_standard_revisions", "smp_unit_actuals"
CODE = sample_data.standard_rows()[0]["code"]
RULE = "当時の標準の1.2倍以下（作成中の例）"
HIDDEN = "（閲覧権限なし）"


@pytest.fixture(autouse=True)
def unprotected(sample):  # noqa: F811
    """過去の版を自由に変えて試す。保護は test_period_protection.py で確かめる。"""
    sql("DELETE FROM managed_table_period_protections")


def sql(statement):
    with SessionLocal() as db:
        result = db.execute(text(statement))
        rows = result.all() if result.returns_rows else None
        db.commit()
        return rows


def actuals(client, code=CODE):
    filters = json.dumps([{"column": "standard_code", "operator": "equals", "value": code}])
    response = client.get(f"/api/data-editor/tables/{table_id(ACTUALS)}", params={"filters": filters})
    assert response.status_code == 200, response.text
    return response.json()


def activate(name=RULE):
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.role == "admin"))
        rule = db.scalar(select(InputRule).where(InputRule.name == name))
        _, error = InputRuleService(db).change_status(admin, rule, "active", str(rule.version), True)
        assert error is None
        return rule.id


def violations(rule_id):
    with SessionLocal() as db:
        return {
            row.row_key["id"]
            for row in db.scalars(
                select(InputRuleViolation).where(
                    InputRuleViolation.rule_id == rule_id, InputRuleViolation.resolved_at.is_(None)
                )
            )
        }


def add_version(client, headers, code, start, quantity, path="rows"):
    values = {"standard_code": code, "valid_from": start, "standard_qty": quantity}
    body = {"values": values} if path == "rows" else {"rows": [{"key": None, "values": values}]}
    return client.post(f"/api/data-editor/tables/{table_id(REVISIONS)}/{path}", headers=headers, json=body)


def save_actual(client, headers, row, **values):
    return client.put(
        f"/api/data-editor/tables/{table_id(ACTUALS)}/rows", headers=headers,
        json={"key": {"id": row["id"]}, "version": row["version"], "values": values},
    )


def form(headers, **changes):
    return {"csrf_token": headers["X-CSRF-Token"], "key_columns": ["standard_code"], "from_column": "valid_from"} | changes


# ---- 計算列

def test_calculated_columns_use_the_version_of_the_month(client):
    login(client)
    data = actuals(client)
    current = float(sample_data.standard_rows()[0]["standard_qty"])
    standards = [float(row["standard_then"]) for row in data["rows"]]
    assert standards[3:] == [current] * 3 and len(set(standards[:3])) == 1 and standards[0] < current
    assert {float(row["standard_unit"]) for row in data["rows"]} == {current}  # LOOKUPは今の値のまま
    # 画面の計算に、同じ版を渡す。
    versions = data["lookup_maps"]["LOOKUPASOF|smp_unit_standard_revisions|standard_qty|standard_code"][f'["{CODE}"]']
    assert versions == [["2026-04-01", None, standards[0]], ["2026-08-01", None, current]]


def test_new_versions_do_not_change_past_rows(client):
    headers, _ = login(client)
    before = [row["standard_then"] for row in actuals(client)["rows"]]
    assert add_version(client, headers, CODE, "2026-10-01", "9").status_code == 200
    after = [row["standard_then"] for row in actuals(client)["rows"]]
    assert after[:-1] == before[:-1] and float(after[-1]) == 9
    sql(f"UPDATE smp_unit_actuals SET work_month = '2026-03-01' WHERE standard_code = '{CODE}' AND work_month = '2026-05-01'")
    rows = actuals(client)["rows"]
    assert rows[0]["standard_then"] is None and rows[0]["difference_then"] == "標準なし"  # 標準がまだない月


def test_truncated_previews_still_have_every_version_of_shown_rows(client, monkeypatch):
    from app.services import data_editor_service

    login(client)
    expected = [row["standard_then"] for row in actuals(client)["rows"]]
    for size in (1, 2, 3):
        monkeypatch.setattr(data_editor_service, "VERSION_PREVIEW_SIZE", size)
        assert [row["standard_then"] for row in actuals(client)["rows"]] == expected


def test_calculated_columns_follow_permissions_of_every_column_used(client):
    login(client, "viewer")
    assert actuals(client)["rows"][0]["standard_then"] != HIDDEN
    for visible in (["standard_code", "standard_qty"], ["standard_code", "valid_from"], ["valid_from", "standard_qty"]):
        with SessionLocal() as db:
            db.execute(update(DataPermission).where(DataPermission.table_id == table_id(REVISIONS)).values(visible_columns=visible))
            db.commit()
        data = actuals(client)
        assert {row["standard_then"] for row in data["rows"]} == {HIDDEN}
        assert not any("LOOKUPASOF" in name for name in data["lookup_maps"])


def test_without_settings_the_value_is_an_error_not_a_crash(client):
    login(client)
    sql("DELETE FROM managed_table_periods")
    assert actuals(client)["rows"][0]["standard_then"] == "#CALC!"


def test_updates_of_versions_are_notified(client):
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.role == "admin"))
        assert table_id(REVISIONS) in DataEditorService(db).related_table_ids(table_id(ACTUALS), admin)


# ---- 入力ルール

def test_rules_use_the_version_of_the_row(client):
    headers, _ = login(client)
    rule = activate()
    rows = actuals(client)["rows"]
    may, august = rows[0], rows[3]
    standard = {name: Decimal(str(row["standard_then"])) for name, row in (("may", may), ("august", august))}
    assert standard["may"] < standard["august"]
    # 8月の標準なら収まる量でも、5月の標準では超える。
    ratio = standard["august"] * Decimal("1.15")
    for row, status in ((may, 422), (august, 200)):
        used = str((ratio * Decimal(str(row["output_qty"]))).quantize(Decimal("0.0001")))
        response = save_actual(client, headers, row, used_qty=used)
        assert response.status_code == status, response.text
    assert may["id"] not in violations(rule) - {row["id"] for row in rows}


def test_version_changes_are_judged_only_for_affected_rows(client):
    headers, _ = login(client)
    rule = activate()
    ids = [row["id"] for row in actuals(client)["rows"]]
    before = violations(rule)
    impact = add_version(client, headers, CODE, "2026-09-01", "0.0001", "impact").json()["impact"]
    assert [(item["rule"], item["count"]) for item in impact] == [(RULE, 2)]
    assert violations(rule) == before
    assert add_version(client, headers, CODE, "2026-09-01", "0.0001").status_code == 200
    assert violations(rule) - before == set(ids[4:])  # 9月と10月だけ
    # 版を直すと解消する。開始日を後ろへずらすと、外れた月は前の版に戻る。
    version = next(iter(sql(f"SELECT id, version FROM smp_unit_standard_revisions WHERE standard_code = '{CODE}' AND valid_from = '2026-09-01'")))
    response = client.put(
        f"/api/data-editor/tables/{table_id(REVISIONS)}/rows", headers=headers,
        json={"key": {"id": version.id}, "version": version.version, "values": {"valid_from": "2026-10-01"}},
    )
    assert response.status_code == 200, response.text
    assert violations(rule) - before == {ids[5]}


def test_moving_a_version_to_another_key_is_judged_on_both_sides(client):
    headers, _ = login(client)
    rule = activate()
    other = sample_data.standard_rows()[1]["code"]
    before = violations(rule)
    added = add_version(client, headers, CODE, "2026-10-01", "0.0001").json()
    assert len(violations(rule) - before) == 1
    version = sql(f"SELECT id, version FROM smp_unit_standard_revisions WHERE standard_code = '{CODE}' AND valid_from = '2026-10-01'")[0]
    response = client.put(
        f"/api/data-editor/tables/{table_id(REVISIONS)}/rows", headers=headers,
        json={"key": {"id": version.id}, "version": version.version, "values": {"standard_code": other}},
    )
    assert response.status_code == 200, (added, response.text)
    moved = violations(rule) - before
    assert moved == {actuals(client, other)["rows"][5]["id"]}


def test_rules_without_a_valid_version_are_not_violated(client):
    headers, _ = login(client)
    activate()
    row = actuals(client)["rows"][0]
    assert row["standard_then"]
    with SessionLocal() as db:
        service = DataEditorService(db)
        managed = service._managed_table(table_id(ACTUALS))
        rules = [rule for rule in service._active_rules(managed) if rule.name == RULE]
        values = {"work_month": date(2026, 1, 1), "standard_code": CODE, "used_qty": Decimal(9), "output_qty": Decimal(1)}
        assert service._rule_violations(managed, rules, [(values, None), (values | {"work_month": None}, None)]) == [{}, {}]
        judged = service._rule_violations(managed, rules, [(values | {"work_month": date(2026, 5, 1)}, None)])
        assert "used_qty" in judged[0]


def test_past_month_input_is_judged_while_editing(client):
    headers, _ = login(client)
    activate()
    row = actuals(client)["rows"][0]
    response = client.post(
        f"/api/data-editor/tables/{table_id(ACTUALS)}/validate", headers=headers,
        json={"rows": [{"key": {"id": row["id"]}, "values": {"used_qty": "999999"}}]},
    )
    assert "used_qty" in response.text and response.status_code == 200, response.text


def test_calculation_ranges_can_use_the_function(client):
    expression = 'AND([used_qty] / LOOKUPASOF("t", "v", [d], "k", [k]) <= 10)'
    choice = parse_choice(expression, "used_qty", frozenset())
    assert choice is None or isinstance(choice, CalculationChoice)
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.role == "admin"))
        column = db.scalar(select(ManagedColumn.id).where(
            ManagedColumn.table_id == table_id(ACTUALS), ManagedColumn.physical_column_name == "used_qty"
        ))
        row, errors = InputRuleService(db).create(admin, table_id(ACTUALS), {
            "kind": "calculate", "calc_mode": "text", "target_column_id": str(column), "name": "比率", "message": "比率",
            "calc_formula": f"[used_qty] / [output_qty] / {sample_data.STANDARD_AS_OF}",
            "limit_min": "null", "limit_max": json.dumps({"kind": "number", "value": "1.2"}),
        })
        assert errors == {}
        choice = parse_choice(row.expression, "used_qty", frozenset())
        assert isinstance(choice, CalculationChoice) and choice.terms[-1][1].kind == "asof"  # 選択肢へ戻せる


# ---- 設定と検査

@pytest.mark.parametrize(
    ("formula", "message"),
    [
        (sample_data.STANDARD_AS_OF.replace(REVISIONS, "smp_items"), "適用期間の設定がありません"),
        (sample_data.STANDARD_AS_OF.replace(REVISIONS, "users"), "特定できません"),
        (sample_data.STANDARD_AS_OF.replace('"standard_code", [', '"reason", ['), "版を区別する列"),
        (sample_data.STANDARD_AS_OF.replace('"standard_qty"', '"nothing"'), "参照先に列がありません"),
        (sample_data.STANDARD_AS_OF.replace("[work_month]", "[used_qty]"), "日付の列に"),
        (sample_data.STANDARD_AS_OF.replace("[standard_code]", "[used_qty]"), "種類が異なります"),
        (sample_data.STANDARD_AS_OF.replace("[work_month]", "[nothing]"), "存在する通常列だけ"),
    ],
)
def test_wrong_formulas_are_rejected(client, formula, message):
    login(client)
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.role == "admin"))
        column = db.scalar(select(ManagedColumn).where(
            ManagedColumn.table_id == table_id(ACTUALS), ManagedColumn.physical_column_name == "used_qty"
        ))
        rule_form = {"kind": "formula", "name": "x", "message": "x", "target_column_id": str(column.id), "expression": f"[used_qty] <= {formula}"}
        _, errors = InputRuleService(db).create(admin, table_id(ACTUALS), rule_form)
        assert message in errors["expression"]
        from app.services.column_metadata_service import ColumnMetadataService

        _, errors = ColumnMetadataService(db).create(admin, table_id(ACTUALS), {
            "physical_column_name": "x", "logical_column_name": "x", "data_type": "numeric",
            "column_kind": "calculated", "calculation_formula": formula, "is_active": "on",
        })
        assert message in errors["calculation_formula"]


def test_settings_can_be_changed_by_admins_only(client):
    headers, _ = login(client)
    url = f"/tables/{table_id(REVISIONS)}/period"
    assert 'value="standard_code" checked' in client.get(url).text
    assert "「原単位コード」ごとに、「適用開始日」から" in client.get(f"/tables/{table_id(REVISIONS)}").text
    assert client.post(url, data=form(headers, version="1", csrf_token="")).status_code == 403
    assert client.post(url, data=form(headers, version="9")).status_code == 400
    client.cookies.clear()
    headers, _ = login(client, "viewer")
    assert client.get(url).status_code == 403
    assert client.post(url, data=form(headers, version="1")).status_code == 403
    assert client.post(f"{url}/delete", data=form(headers, version="1")).status_code == 403
    assert url not in client.get(f"/tables/{table_id(REVISIONS)}").text


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"key_columns": []}, "必須項目"), ({"from_column": ""}, "必須項目"), ({"key_columns": ["nothing"]}, "列から選んで"),
        ({"from_column": "reason"}, "日付の列から"), ({"to_column": "reason"}, "日付の列から"),
        ({"to_column": "valid_from"}, "別の列を"), ({"key_columns": ["reason"]}, "一意制約がありません"),
        ({"key_columns": ["standard_code", "valid_from"]}, "別の列を"),
    ],
)
def test_wrong_settings_are_rejected(client, changes, message):
    headers, _ = login(client)
    response = client.post(f"/tables/{table_id(REVISIONS)}/period", data=form(headers, version="1", **changes))
    assert response.status_code == 400 and message in response.text
    assert 'name="version" value="1"' in response.text


def test_settings_in_use_cannot_be_changed(client):
    headers, _ = login(client)
    url = f"/tables/{table_id(REVISIONS)}/period"
    # 計算列で使用中。
    response = client.post(f"{url}/delete", data=form(headers, version="1"))
    assert response.status_code == 409 and "計算列で使用中" in response.text
    sql("ALTER TABLE smp_unit_standard_revisions ADD COLUMN valid_to DATE")
    with SessionLocal() as db:
        db.add(ManagedColumn(
            table_id=table_id(REVISIONS), physical_column_name="valid_to", logical_column_name="適用終了日",
            data_type="date", is_active=True, version=1,
        ))
        db.commit()
    rule = activate()
    response = client.post(url, data=form(headers, version="1", to_column="valid_to"))
    assert response.status_code == 400 and "入力ルールで使用中" in response.text
    assert client.post(url, data=form(headers, version="1"), follow_redirects=False).status_code == 303  # 変更なしは通る
    sql(f"UPDATE input_rules SET status = 'disabled' WHERE id = {rule}")
    assert client.post(url, data=form(headers, version="2", to_column="valid_to"), follow_redirects=False).status_code == 303
    # 終了日を含む。終わった版の後は、値がない。
    sql(f"UPDATE smp_unit_standard_revisions SET valid_to = '2026-09-01' WHERE standard_code = '{CODE}' AND valid_from = '2026-08-01'")
    sql(f"UPDATE smp_unit_standard_revisions SET valid_to = '2026-07-31' WHERE standard_code = '{CODE}' AND valid_from = '2026-04-01'")
    values = [row["standard_then"] for row in actuals(client)["rows"]]
    assert all(values[:5]) and values[5] is None
    sql("DELETE FROM managed_columns WHERE physical_column_name LIKE '%_then'")
    assert client.post(f"{url}/delete", data=form(headers, version="3"), follow_redirects=False).status_code == 303
    with SessionLocal() as db:
        assert db.get(ManagedTablePeriod, table_id(REVISIONS)) is None
        operations = db.scalars(select(AuditLog.operation).where(AuditLog.entity_type == "table_period").order_by(AuditLog.id)).all()
        assert operations == ["INSERT", "UPDATE", "UPDATE", "DELETE"]
    entry = next(item for item in client.get("/api/audit-logs").json()["items"] if item["entity_type"] == "table_period")
    assert entry["entity_label"] == "適用期間"


def test_columns_used_by_periods_cannot_be_renamed(client):
    from app.services.input_rule_service import rules_using_column

    with SessionLocal() as db:
        managed = db.scalar(select(ManagedTable).where(ManagedTable.physical_table_name == REVISIONS))
        for name in ("standard_code", "valid_from", "standard_qty"):
            assert RULE in rules_using_column(db, managed, name)
        assert RULE not in rules_using_column(db, managed, "reason")


# ---- 選択肢からの作成

ASOF = Term(
    "asof", table="t", result="v", basis="d", conditions=(("k", "column", "key"), ("site", "value", "東京")),
)
LABELS = Labels(
    {"d": "年月", "key": "コード", "x": "使用量"}, {"t": "標準表"}, {("t", "v"): "標準", ("t", "site"): "拠点", ("t", "k"): "コード"},
)


@pytest.mark.parametrize("blank_as_zero", [False, True])
@pytest.mark.parametrize("required", [False, True])
def test_terms_round_trip(blank_as_zero, required):
    choice = CalculationChoice(
        "x", (("", Term("column", "x")), ("/", Term("number", "1.2"))), maximum=ASOF,
        blank_as_zero=blank_as_zero, required=required,
    )
    expression = build_calculation(choice)
    assert 'LOOKUPASOF("t", "v", [d], "k", [key], "site", "東京")' in expression
    assert parse_choice(expression, "x") == choice
    reversed_choice = CalculationChoice("key", (("", ASOF), ("*", Term("column", "x"))), minimum=Term("number", "1"))
    assert parse_choice(build_calculation(reversed_choice), "key") == reversed_choice
    assert describe(choice, LABELS, "number").endswith("標準表の「標準」（「年月」の時点、拠点が「東京」）以下")


@pytest.mark.parametrize("calculation", [{}, {"calculation": "*", "calculation_value": "1.2"}])
@pytest.mark.parametrize("required", [False, True])
def test_comparisons_round_trip(calculation, required):
    choice = RuleChoice(
        "lookup", "x", required, operator="<=", lookup_table="t", lookup_key="k", lookup_reference="key",
        lookup_result="v", lookup_basis="d", **calculation,
    )
    expression = build_expression(choice)
    assert parse_choice(expression, "x") == choice
    assert ("ISBLANK(LOOKUPASOF" in expression) is bool(calculation)
    assert "標準表の「標準」（「年月」の時点）" in describe(choice, LABELS, "number")
    assert form_values(choice)["lookup_basis"] == "d"


@pytest.mark.parametrize(
    "expression",
    [
        '[x] <= LOOKUPASOF("t", "v", [d], "k", [key]) * 1.2',  # 版がないと0になる。読み替えない
        'OR(ISBLANK(LOOKUPASOF("t", "v", [d], "k", [key])), [x] <= LOOKUPASOF("t", "v", [d], "k", [key]))',
        'OR(ISBLANK(LOOKUPASOF("t", "v", [d], "k", [key])), [x] <= LOOKUPASOF("t", "w", [d], "k", [key]) * 2)',
        '[x] = LOOKUPASOF("t", "v", [d], "k", [key], "s", "y")',
        'OR(ISBLANK([y]), [x] >= 1)', 'OR(ISBLANK([x]), [x] >= [y])',
    ],
)
def test_other_forms_are_kept_as_formulas(expression):
    choice = parse_choice(expression, "x")
    assert choice is None or isinstance(choice, CalculationChoice)
    if choice is not None:
        # 選択肢へ戻す場合は、同じ意味の式に戻る。
        assert parse_choice(build_calculation(choice), "x") == choice


def rule_form(**changes):
    with SessionLocal() as db:
        column = db.scalar(select(ManagedColumn.id).where(
            ManagedColumn.table_id == table_id(ACTUALS), ManagedColumn.physical_column_name == "used_qty"
        ))
    return {"target_column_id": str(column), "name": "選択肢"} | changes


def asof_form(**changes):
    term = {
        "kind": "asof", "table": REVISIONS, "result": "standard_qty", "basis": "work_month",
        "conditions": [{"column": "standard_code", "kind": "column", "value": "standard_code"}],
    } | changes
    return rule_form(
        kind="calculate", limit_min="null", limit_max=json.dumps(term),
        terms=json.dumps([
            {"kind": "column", "value": "used_qty"}, {"kind": "column", "operator": "/", "value": "output_qty"},
            {"kind": "number", "operator": "/", "value": "1.2"},
        ]),
    )


def lookup_form(**changes):
    return rule_form(
        kind="lookup", operator="<=", calc="*", calc_value="2", lookup_basis="work_month", lookup_table=REVISIONS,
        lookup_key="standard_code", lookup_reference="standard_code", lookup_result="standard_qty",
    ) | changes


def post_rule(client, headers, form):
    return client.post(f"/tables/{table_id(ACTUALS)}/input-rules", data=form, headers=headers)


def test_rules_made_from_choices_work_like_formulas(client):
    headers, _ = login(client)
    assert post_rule(client, headers, asof_form()).status_code == 200
    formula, choices = activate(), activate("選択肢")
    assert violations(choices) == violations(formula)
    assert "（「年月」の時点）以下" in client.get(f"/tables/{table_id(ACTUALS)}").text


def test_rules_made_from_choices_can_be_edited(client):
    headers, _ = login(client)
    for form in (asof_form(), lookup_form(name="比較")):
        response = post_rule(client, headers, form)
        assert response.status_code == 200 and "field-error" not in response.text, response.text
    with SessionLocal() as db:
        ids = {row.name: row.id for row in db.scalars(select(InputRule).where(InputRule.name.in_(["選択肢", "比較"])))}
    url = f"/tables/{table_id(ACTUALS)}/input-rules"
    page = client.get(f"{url}/{ids['選択肢']}/edit").text
    assert '"kind": "asof"' in page and '"basis": "work_month"' in page and '"period_keys": ["standard_code"]' in page
    page = client.get(f"{url}/{ids['比較']}/edit").text
    assert 'value="work_month" selected>「年月」の日に有効な値' in page


def test_comparison_is_not_judged_without_a_version(client):
    headers, _ = login(client)
    assert post_rule(client, headers, lookup_form()).status_code == 200
    activate("選択肢")
    with SessionLocal() as db:
        service = DataEditorService(db)
        managed = service._managed_table(table_id(ACTUALS))
        rules = [rule for rule in service._active_rules(managed) if rule.name == "選択肢"]
        values = {"work_month": date(2026, 1, 1), "standard_code": CODE, "used_qty": Decimal(9)}
        judged = service._rule_violations(
            managed, rules, [(values, None), (values | {"work_month": date(2026, 5, 1)}, None)]
        )
        assert judged[0] == {} and "used_qty" in judged[1]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"table": "smp_items"}, "適用期間を設定した表"), ({"table": "users"}, "適用期間を設定した表"),
        ({"result": "reason"}, "数値の列"), ({"result": "nothing"}, "使う値の列"), ({"basis": "used_qty"}, "日付の列"),
        ({"basis": ""}, "日付の列"), ({"conditions": []}, "すべて指定"),
        ({"conditions": [{"column": "standard_code", "kind": "column", "value": "x"}]}, "この表の列"),
        ({"conditions": [{"column": "standard_code", "kind": "value", "value": ""}]}, "値を指定"),
        ({"conditions": [{"column": "reason", "kind": "value", "value": "a"}]}, "すべて指定"),
    ],
)
def test_wrong_terms_are_rejected(client, changes, message):
    headers, _ = login(client)
    response = post_rule(client, headers, asof_form(**changes))
    assert response.status_code == 400 and message in response.text
    assert '"kind": "asof"' in response.text  # 入力を失わない


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"lookup_basis": "used_qty"}, "日付の列"), ({"lookup_basis": "nothing"}, "日付の列"),
        ({"lookup_table": "smp_unit_standards", "lookup_key": "code"}, "適用期間を設定した表"),
        ({"lookup_key": "valid_from"}, "版を区別する列"), ({"lookup_result": "reason"}, "同じ種類"),
    ],
)
def test_wrong_comparisons_are_rejected(client, changes, message):
    headers, _ = login(client)
    response = post_rule(client, headers, lookup_form(**changes))
    assert response.status_code == 400 and message in response.text
