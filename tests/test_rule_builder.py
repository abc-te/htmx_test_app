import json

import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.models.input_rule import InputRule
from app.services.formula_engine import is_condition, parse_formula
from app.services.rule_builder import Labels, RuleChoice, build_expression, describe, parse_choice
from conftest import login
from test_input_rules import LEVEL_RULE, departments, get_rule, put_row, department, set_status  # noqa: F401

CHOICES = [
    (RuleChoice("range", "a", minimum="0"), "[a] >= 0", "「A」は0以上"),
    (RuleChoice("range", "a", minimum="-1.5", maximum="100"), "AND([a] >= -1.5, [a] <= 100)", "「A」は-1.5以上、100以下"),
    (RuleChoice("range", "a", required=True), "NOT(ISBLANK([a]))", "「A」は空欄以外"),
    (RuleChoice("range", "a", True, maximum="5"), "AND(NOT(ISBLANK([a])), [a] <= 5)", "「A」は空欄以外、5以下"),
    (RuleChoice("compare", "a", operator=">=", other="b"), "[a] >= [b]", "「A」は「B」以上"),
    (
        RuleChoice("compare", "a", operator="<=", other="b", calculation="*", calculation_value="0.8"),
        "[a] <= [b] * 0.8", "「A」は（「B」×0.8）以下",
    ),
    (
        RuleChoice(
            "lookup", "a", True, operator="=", calculation="+", calculation_value="1", lookup_table="t",
            lookup_key="code", lookup_reference="b", lookup_result="v",
        ),
        'AND(NOT(ISBLANK([a])), [a] = LOOKUP("t", "code", [b], "v") + 1)',
        "「A」は空欄以外、（T表の「値」＋1）と同じ値",
    ),
]
LABELS = Labels({"a": "A", "b": "B"}, {"t": "T表"}, {("t", "v"): "値"})


@pytest.mark.parametrize(("choice", "expression", "sentence"), CHOICES)
def test_choices_round_trip(choice, expression, sentence):
    assert build_expression(choice) == expression
    assert is_condition(parse_formula(expression))
    assert parse_choice(expression, "a") == choice
    assert describe(choice, LABELS, "number") == sentence


def test_date_choice_round_trip():
    choice = RuleChoice("range", "a", minimum="2026-01-01", maximum="2026-12-31")
    expression = build_expression(choice)
    assert expression == 'AND([a] >= "2026-01-01", [a] <= "2026-12-31")'
    assert parse_choice(expression, "a") == choice
    assert describe(choice, LABELS, "date") == "「A」は2026-01-01以降、2026-12-31以前"


@pytest.mark.parametrize(
    "expression",
    ["OR([a] > 1, [a] < 0)", "[b] >= 1", "AND([a] >= 1, [a] >= 2)", "[a] > 1",
     "[a] * 2 > 6", "[a] <= [b] * [c]", 'IF([b] = 1, [a] > 1, [a] > 2)', "[a] >="],
)
def test_other_formulas_are_not_treated_as_choices(expression):
    assert parse_choice(expression, "a") is None


def post(client, headers, table_id, columns, **values):
    data = {"target_column_id": columns["department_level"]} | values
    return client.post(f"/tables/{table_id}/input-rules", headers=headers, data=data)


def latest():
    with SessionLocal() as db:
        return db.scalars(select(InputRule).order_by(InputRule.id.desc())).first()


def test_range_rule_is_created_without_formula_and_enforced(client, departments):  # noqa: F811
    headers, _ = login(client)
    table_id, columns = departments
    response = post(client, headers, table_id, columns, kind="range", min="1", max="3")
    assert response.status_code == 200
    rule = latest()
    assert rule.expression == "AND([department_level] >= 1, [department_level] <= 3)"
    assert rule.name == "「department_level」は1以上、3以下"
    assert rule.message == "「department_level」は1以上、3以下にしてください。"
    assert "式を見る" in response.text
    set_status(client, headers, rule, "active")
    rejected = put_row(client, headers, table_id, department("D2").id, 1, {"department_level": 4})
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["fields"]["department_level"] == rule.message


def test_lookup_rule_with_calculation_matches_handwritten_formula(client, departments):  # noqa: F811
    headers, _ = login(client)
    table_id, columns = departments
    response = post(
        client, headers, table_id, columns, kind="lookup", operator="=", lookup_reference="parent_department_code",
        lookup_table="m_departments", lookup_key="code", lookup_result="department_level",
        calc="+", calc_value="1", message="親の1つ下にしてください。",
    )
    assert response.status_code == 200
    rule = latest()
    assert rule.expression == LEVEL_RULE
    assert rule.message == "親の1つ下にしてください。"
    assert rule.name == "「department_level」は（部署の「department_level」＋1）と同じ値"

    edit = client.get(f"/tables/{table_id}/input-rules/{rule.id}/edit").text
    assert 'value="lookup" checked' in edit
    assert 'data-selected="m_departments"' in edit and 'data-selected="department_level"' in edit
    options = json.loads(edit.split('id="rule-options">')[1].split("</script>")[0])
    assert options["tables"][0]["name"] == "m_departments"
    assert [column["name"] for column in options["tables"][0]["columns"] if column["unique"]] == ["id", "code"]


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"kind": "range"}, "下限か上限を入力するか"),
        ({"kind": "range", "min": "abc"}, "数値を入力してください"),
        ({"kind": "range", "min": "10", "max": "9"}, "上限は下限以上"),
        ({"kind": "range", "min": '1) OR (1 = 1'}, "数値を入力してください"),
        ({"kind": "compare", "operator": ">="}, "比べる列を選んでください"),
        ({"kind": "compare", "operator": ">=", "other_column": "department_level"}, "別の列"),
        ({"kind": "compare", "operator": ">=", "other_column": "code"}, "同じ種類"),
        ({"kind": "compare", "operator": "LIKE", "other_column": "id"}, "比べ方を選んでください"),
        ({"kind": "compare", "operator": ">=", "other_column": "id", "calc": "*", "calc_value": "x"}, "計算に使う数"),
        ({"kind": "compare", "operator": ">=", "other_column": "id", "calc": "/", "calc_value": "0"}, "0では割れません"),
        ({"kind": "lookup", "operator": "="}, "別の表を選んでください"),
        ({"kind": "lookup", "operator": "=", "lookup_table": "m_departments", "lookup_reference": "code",
          "lookup_key": "code", "lookup_result": "name"}, "制限する列と同じ種類"),
        ({"kind": "lookup", "operator": "=", "lookup_table": "m_departments", "lookup_reference": "name",
          "lookup_key": "name", "lookup_result": "department_level"}, "一意制約"),
        ({"kind": "unknown"}, "制限の方法を選んでください"),
        ({"kind": "formula", "name": "n", "message": "m"}, "必須項目です"),
        ({"kind": "range", "min": "1", "target_column_id": ""}, "制限する列を選んでください"),
    ],
)
def test_invalid_choices_are_rejected_and_input_is_kept(client, departments, values, message):  # noqa: F811
    headers, _ = login(client)
    table_id, columns = departments
    response = post(client, headers, table_id, columns, **values)
    assert response.status_code == 400
    assert message in response.text
    assert latest() is None
    if values["kind"] in {"range", "compare", "lookup", "formula"}:
        assert f'value="{values["kind"]}" checked' in response.text


def test_text_columns_allow_only_equality(client, departments):  # noqa: F811
    headers, _ = login(client)
    table_id, columns = departments
    base = {"target_column_id": columns["name"], "kind": "compare", "other_column": "code"}
    rejected = post(client, headers, table_id, columns, **base, operator=">=")
    assert "同じか異なるかだけ" in rejected.text
    ranged = post(client, headers, table_id, columns, target_column_id=columns["name"], kind="range", min="1")
    assert "数値か日付の列だけ" in ranged.text
    assert post(client, headers, table_id, columns, **base, operator="!=").status_code == 200
    assert latest().expression == "[name] != [code]"


def test_draft_rule_can_be_changed_from_choices_to_formula(client, departments):  # noqa: F811
    headers, _ = login(client)
    table_id, columns = departments
    post(client, headers, table_id, columns, kind="range", min="1")
    rule = latest()
    url = f"/tables/{table_id}/input-rules/{rule.id}"
    changed = client.put(url, headers=headers, data={
        "target_column_id": columns["department_level"], "kind": "formula", "version": rule.version,
        "expression": "[department_level] * 2 <= 10", "name": "式", "message": "式の文",
    })
    assert changed.status_code == 200
    assert get_rule(rule.id).expression == "[department_level] * 2 <= 10"
    # 計算結果の範囲として表せる式は、選択肢で編集できる。
    assert 'value="calculate" checked' in client.get(f"{url}/edit").text

    stale = client.put(url, headers=headers, data={
        "target_column_id": columns["department_level"], "kind": "range", "min": "7", "version": 1,
    })
    assert stale.status_code == 400
    assert 'name="version" value="1"' in stale.text and 'value="7"' in stale.text


def test_table_detail_has_tabs_and_explains_the_difference(client, departments):  # noqa: F811
    login(client)
    table_id, _ = departments
    page = client.get(f"/tables/{table_id}").text
    for key in ("overview", "columns", "rules", "proposals", "history"):
        assert f'data-tab="{key}"' in page and f'id="panel-{key}"' in page
    assert page.count("<h1>") == 1
    assert "DBの列は変わりません" in page
    assert "DBの構造変更を提案" in page
    login(client, "viewer")
    viewer_page = client.get(f"/tables/{table_id}").text
    assert "DBの構造変更を提案" not in viewer_page and "説明・管理情報を直す" not in viewer_page


def test_proposal_shows_next_actions_as_buttons(client, departments):  # noqa: F811
    headers, _ = login(client)
    table_id, _ = departments
    data = {"table": {"schema_name": "public", "physical_table_name": "m_departments"}, "columns": []}
    client.post(f"/tables/{table_id}/change-proposals", headers=headers,
                data={"title": "案", "proposal_json": json.dumps(data)})
    page = client.get("/change-proposals/1").text
    assert 'name="status" value="review"' in page and "確認を依頼する" in page
    assert 'class="is-current" aria-current="step">作成中' in page
    client.post("/change-proposals/1/status", headers=headers, data={"status": "review", "version": 1})
    page = client.get("/change-proposals/1").text
    assert "承認する" in page and "却下する" in page and "作成中に戻す" in page
    client.post("/change-proposals/1/status", headers=headers, data={"status": "rejected", "version": 2})
    page = client.get("/change-proposals/1").text
    assert "is-rejected" in page and "作成中に戻す" in page and "承認する" not in page
