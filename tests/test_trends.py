import json
from datetime import date
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import delete, select, text, update

from app import sample_data
from app.database import SessionLocal
from app.models.audit_log import AuditLog
from app.models.data_permission import DataPermission
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.trend_view import TrendStandardPeriod, TrendView
from app.models.user import User
from app.services.trend_service import Revision, TrendError, TrendService, standard_at
from conftest import login
from test_sample_data import sample, table_id  # noqa: F401

pytestmark = pytest.mark.usefixtures("sample")
NAME = "【サンプル】原単位の月次推移"
DATED = "【サンプル】原単位の月次推移（当時の標準）"
PERIOD = {
    "standard_reference": "standard_code", "row_columns": ["standard_code"], "standard_key": "standard_code",
    "standard_table": "smp_unit_standard_revisions", "standard_result": "standard_qty", "standard_from": "valid_from",
}


def view_id(name=NAME):
    with SessionLocal() as db:
        return db.scalar(select(TrendView.id).where(TrendView.name == name))


def page(keyword=None, start=None, end=None, login_id="admin", number=1, name=NAME):
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.login_id == login_id))
        return TrendService(db).page(user, db.get(TrendView, view_id(name)), start, end, keyword, number)


def sql(statement):
    with SessionLocal() as db:
        db.execute(text(statement))
        db.commit()


def row(code="ITM-001-M02", **options):
    return next(item for item in page(keyword=code, **options)["rows"] if item.key == (code,))


def form(headers, **changes):
    return {
        "csrf_token": headers["X-CSRF-Token"], "table_id": table_id("smp_unit_actuals"), "name": "試し",
        "month_column": "work_month", "numerator_column": "used_qty", "denominator_column": "output_qty",
        "row_columns": ["resource_code"], "digits": "3", "warning_pct": "10", "alert_pct": "20",
    } | changes


def test_months_are_columns_and_values_are_ratios_of_totals():
    data = page()
    assert [month.isoformat()[:7] for month in data["months"]] == [f"2026-{month:02}" for month in range(5, 11)]
    assert (data["total"], data["pages"], len(data["rows"])) == (80, 2, 50)
    assert len(page(number=2)["rows"]) == 30
    before = row()
    # 同じ月に2行あれば、行ごとの割合の平均ではなく、合計同士で割る。
    sql("INSERT INTO smp_unit_actuals (work_month, standard_code, resource_code, output_qty, used_qty, version) "
        "VALUES ('2026-05-20', 'ITM-001-M02', 'M02', 1000, 9000, 1)")
    with SessionLocal() as db:
        used, output = db.execute(text(
            "SELECT SUM(used_qty), SUM(output_qty) FROM smp_unit_actuals "
            "WHERE standard_code = 'ITM-001-M02' AND work_month BETWEEN '2026-05-01' AND '2026-05-31'"
        )).one()
    after = row()
    assert after.cells[0].records == 2
    assert float(after.cells[0].value) == pytest.approx(used / output)
    assert after.cells[0].value != before.cells[0].value and after.cells[1].value == before.cells[1].value
    assert (after.cells[0].level, after.chart["values"][0]) == ("alert-high", pytest.approx(used / output))


def test_marked_cells_match_the_rows_over_the_standard():
    cells = [cell for number in (1, 2) for item in page(number=number)["rows"] for cell in item.cells]
    assert sum(cell.level == "alert-high" for cell in cells) == len(sample_data.OVER_STANDARD)
    assert all(abs(cell.difference) <= 20 for cell in cells if not cell.level.startswith("alert"))
    assert any(cell.level == "warning-high" for cell in cells)


def test_missing_and_invalid_months_are_not_zero():
    sql("DELETE FROM smp_unit_actuals WHERE standard_code = 'ITM-001-M02' AND work_month = '2026-06-01'")
    sql("UPDATE smp_unit_actuals SET output_qty = 0 WHERE standard_code = 'ITM-001-M02' AND work_month = '2026-07-01'")
    item = row()
    assert [cell.state for cell in item.cells] == ["value", "empty", "invalid", "value", "value", "value"]
    assert item.chart["values"][1] is None and item.chart["values"][2] is None
    assert item.chart["states"][1:3] == ["未入力", "計算できない"]


def test_period_is_limited_and_tolerates_wrong_input():
    assert len(page(start="2026-06", end="2026-07")["months"]) == 2
    assert page(start="2026-07", end="2026-06")["months"][0].month == 6
    data = page(start="2010-01", end="2026-10")
    assert len(data["months"]) == 36 and "36か月" in data["note"]
    for start, end in (("abc", "2026-99"), ("0001-01", "9999-12"), ("", "")):
        assert len(page(start=start, end=end)["months"]) == 6
    assert page(start="2030-01", end="2030-02")["rows"] == []


def test_names_come_from_references_and_can_be_searched():
    item = row()
    assert item.labels == ["ポンプ本体 A型 / アルミ材 A5052"]
    assert item.standard is not None
    assert page(keyword="アルミ材")["total"] == 10
    assert page(keyword="ポンプ本体 A型")["total"] == 4
    assert page(keyword="itm-001")["total"] == 4
    assert page(keyword="%")["total"] == page(keyword="_")["total"] == 0


def test_names_and_standards_follow_permissions():
    viewer = page(login_id="viewer")
    assert viewer["standard_label"] == "標準原単位"
    with SessionLocal() as db:
        db.execute(update(DataPermission).where(DataPermission.table_id == table_id("smp_resources")).values(visible_columns=["id", "code"]))
        db.execute(update(DataPermission).where(DataPermission.table_id == table_id("smp_unit_standards")).values(visible_columns=["code", "item_code", "resource_code"]))
        db.commit()
    item = row(login_id="viewer")
    assert item.labels == ["ポンプ本体 A型"]
    assert item.standard is None and all(not cell.level and cell.difference is None for cell in item.cells)
    assert page(login_id="viewer")["standard_label"] == ""
    assert page(keyword="アルミ材", login_id="viewer")["total"] == 0  # 見えない名前では探せない
    with SessionLocal() as db:
        db.execute(delete(DataPermission).where(DataPermission.table_id == table_id("smp_unit_standards")))
        db.commit()
    assert row(login_id="viewer").labels == [""]


@pytest.mark.parametrize("visible", [["work_month", "standard_code", "used_qty"], ["work_month", "output_qty", "used_qty"]])
def test_trend_is_hidden_without_permission_for_every_column(client, visible):
    with SessionLocal() as db:
        db.execute(update(DataPermission).where(DataPermission.table_id == table_id("smp_unit_actuals")).values(visible_columns=visible))
        db.commit()
    login(client, "viewer")
    assert NAME not in client.get("/trends").text
    assert client.get(f"/trends?view={view_id()}").status_code == 404
    assert client.get(f"/trends/{view_id()}/export").status_code == 404


def test_screen_shows_the_matrix_and_chart_values(client):
    login(client, "viewer")
    body = client.get(f"/trends?view={view_id()}&q=ITM-001-M02").text
    assert "2026<br>5月" in body and "ポンプ本体 A型 / アルミ材 A5052" in body
    assert 'class="trend-open" data-trend=' in body and "/trends/new" not in body and "設定を直す" not in body
    assert client.get("/trends").status_code == 200
    sql("UPDATE smp_items SET name = '<b onclick=x>''\"' WHERE code = 'ITM-001'")
    body = client.get(f"/trends?view={view_id()}&q=ITM-001-M02").text
    assert "<b onclick" not in body


def test_cell_links_open_only_the_rows_of_the_month(client):
    login(client)
    link = row().links[1]
    query = parse_qs(urlparse(link).query)
    filters = json.loads(query["row"][0])
    assert filters["work_month"] == {"operator": "between", "value": "2026-06-01", "value_to": "2026-06-30"}
    conditions = [
        {"column": name} | (value if isinstance(value, dict) else {"operator": "equals", "value": value})
        for name, value in filters.items()
    ]
    result = client.get(
        f"/api/data-editor/tables/{query['table'][0]}", params={"filters": json.dumps(conditions)}
    ).json()
    assert result["total"] == 1 and result["rows"][0]["work_month"] == "2026-06-01"


def test_csv_has_one_row_per_key_and_the_same_permissions(client):
    login(client, "viewer")
    response = client.get(f"/trends/{view_id()}/export?q=ITM-001")
    assert response.content.startswith(b"\xef\xbb\xbf")
    lines = response.content.decode("utf-8-sig").splitlines()
    assert lines[0] == "原単位コード,原単位コード（名前）,標準原単位,2026-05,2026-06,2026-07,2026-08,2026-09,2026-10"
    assert len(lines) == 5
    cells = lines[1].split(",")
    item = row(cells[0])
    assert Decimal(cells[3]) == item.cells[0].value.quantize(Decimal("0.0001"))
    assert len(client.get(f"/trends/{view_id()}/export").text.splitlines()) == 81


def test_admin_can_add_edit_and_hide(client):
    headers, _ = login(client)
    response = client.post("/trends", data=form(headers), follow_redirects=False)
    assert response.status_code == 303, response.text
    created = view_id("試し")
    assert client.get(response.headers["location"]).text.count('class="trend-open"') == 8
    assert 'value="resource_code" checked' in client.get(f"/trends/{created}/edit").text

    saved = client.post(f"/trends/{created}", data=form(headers, name="直した", version="1"), follow_redirects=False)
    assert saved.status_code == 303
    stale = client.post(f"/trends/{created}", data=form(headers, name="古い画面", version="1"))
    assert stale.status_code == 400 and 'name="version" value="1"' in stale.text
    assert view_id("古い画面") is None

    hide = {"csrf_token": headers["X-CSRF-Token"], "version": "2", "active": "false"}
    assert client.post(f"/trends/{created}/active", data=hide | {"version": "1"}).status_code == 409
    assert client.post(f"/trends/{created}/active", data=hide, follow_redirects=False).status_code == 303
    assert "直した（表示していません）" in client.get("/trends").text
    with SessionLocal() as db:
        operations = db.scalars(select(AuditLog.operation).where(AuditLog.entity_type == "trend_view", AuditLog.entity_id == created).order_by(AuditLog.id)).all()
    assert operations == ["INSERT", "UPDATE", "DISABLE"]
    logs = client.get("/api/audit-logs").json()["items"]
    entry = next(item for item in logs if item["entity_type"] == "trend_view")
    assert entry["entity_label"] == "推移" and entry["changes"][0]["label"] == "有効"
    client.cookies.clear()
    login(client, "viewer")
    assert "直した" not in client.get("/trends").text
    assert client.get(f"/trends?view={created}").status_code == 404
    assert client.get(f"/trends/{created}/export").status_code == 404


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"name": ""}, "必須項目です。"), ({"row_columns": []}, "必須項目です。"),
        ({"month_column": "used_qty"}, "日付の列から"), ({"numerator_column": "reason"}, "数値の列から"),
        ({"numerator_column": "actual_unit"}, "数値の列から"), ({"row_columns": ["1; DROP TABLE users"]}, "このテーブルの列から"),
        ({"row_columns": ["used_qty"]}, "別の列を"), ({"row_columns": ["id", "standard_code", "resource_code", "reason", "version"]}, "このテーブルの列から"),
        ({"digits": "11"}, "0から10"), ({"alert_pct": "5"}, "注意の差異率以上"), ({"warning_pct": "NaN"}, "0より大きく"),
        ({"standard_reference": "standard_code"}, "行にする列の中から"),
        ({"standard_reference": "resource_code"}, "比べる場合は必須"),
        ({"standard_reference": "resource_code", "standard_table": "users", "standard_key": "login_id", "standard_result": "id"}, "管理対象のテーブル"),
        ({"standard_reference": "resource_code", "standard_table": "smp_unit_standards", "standard_key": "resource_code", "standard_result": "standard_qty"}, "重複しない列"),
        (PERIOD | {"standard_from": ""}, "重複しない列を選ぶか"), (PERIOD | {"standard_from": "reason"}, "日付の列から"),
        (PERIOD | {"standard_to": "users"}, "日付の列から"), (PERIOD | {"standard_to": "valid_from"}, "別の列を"),
        (PERIOD | {"standard_from": "", "standard_to": "valid_from"}, "必須です"),
        ({"standard_reference": "resource_code", "standard_table": "smp_unit_actuals", "standard_key": "resource_code", "standard_result": "used_qty", "standard_from": "work_month"}, "一意制約がありません"),
        ({"standard_reference": "resource_code", "standard_table": "smp_resources", "standard_key": "id", "standard_result": "price"}, "同じ種類の列"),
        ({"standard_reference": "resource_code", "standard_table": "smp_resources", "standard_key": "code", "standard_result": "name"}, "数値の列から"),
        ({"table_id": "0"}, "対象テーブルを選んでください"),
    ],
)
def test_invalid_settings_are_rejected(client, changes, message):
    headers, _ = login(client)
    response = client.post("/trends", data=form(headers, **changes))
    assert response.status_code == 400 and message in response.text
    assert view_id("試し") is None


def test_only_admins_with_a_token_can_change_settings(client):
    headers, _ = login(client)
    assert client.post("/trends", data=form(headers, csrf_token="")).status_code == 403
    client.cookies.clear()
    headers, _ = login(client, "viewer")
    target = view_id()
    assert client.post("/trends", data=form(headers)).status_code == 403
    assert client.post(f"/trends/{target}", data=form(headers, version="1")).status_code == 403
    assert client.post(f"/trends/{target}/active", data={"csrf_token": headers["X-CSRF-Token"], "version": "1"}).status_code == 403
    assert client.get("/trends/new").status_code == client.get(f"/trends/{target}/edit").status_code == 403


def test_changed_tables_show_a_reason(client):
    login(client)
    with SessionLocal() as db:
        db.execute(update(ManagedColumn).where(ManagedColumn.table_id == table_id("smp_unit_actuals"), ManagedColumn.physical_column_name == "output_qty").values(is_active=False))
        db.commit()
    with pytest.raises(TrendError, match="output_qty"):
        page()
    response = client.get(f"/trends?view={view_id()}")
    assert response.status_code == 200 and "設定した列がテーブルにありません" in response.text
    assert client.get(f"/trends/{view_id()}/export").status_code == 409
    with SessionLocal() as db:
        db.execute(update(ManagedTable).where(ManagedTable.id == table_id("smp_unit_actuals")).values(is_active=False))
        db.commit()
    assert NAME not in client.get("/trends").text


def test_blank_keys_are_grouped_and_linked(client):
    headers, _ = login(client)
    client.post("/trends", data=form(headers, row_columns=["reason"]))
    rows = page(name="試し")["rows"]
    blank = next(item for item in rows if item.key == (None,))
    assert all(cell.state == "value" for cell in blank.cells)
    assert json.loads(parse_qs(urlparse(blank.links[0]).query)["row"][0])["reason"] == {"operator": "empty"}
    assert "（空欄）" in client.get(f"/trends?view={view_id('試し')}").text


def test_sample_trends_are_added_once_and_removed():
    with SessionLocal() as db:
        db.execute(delete(TrendView).where(TrendView.name == NAME))
        db.commit()
    assert sample_data.add_rules()["推移"] == 1
    assert not any(sample_data.add_rules().values())
    sample_data.drop()
    with SessionLocal() as db:
        assert db.scalars(select(TrendView)).all() == []
        assert db.scalars(select(TrendStandardPeriod)).all() == []


def revisions(*rows):
    return [Revision(date.fromisoformat(start), date.fromisoformat(end) if end else None, value) for start, end, value in rows]


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([], (None, False)),
        ([("2026-05-01", None, 1)], (1, False)),
        ([("2026-05-01", "2026-05-31", 1)], (1, False)),          # 終了日はその日を含む
        ([("2026-04-01", "2026-04-30", 1)], (None, False)),
        ([("2026-04-01", "2026-05-01", 1)], (1, True)),           # 月初だけ有効
        ([("2026-04-01", "2026-05-31", 1), ("2026-06-01", None, 2)], (1, False)),
        ([("2026-04-01", None, 1), ("2026-05-01", None, 2)], (2, False)),
        ([("2026-04-01", None, 1), ("2026-05-02", None, 2)], (1, True)),
        ([("2026-05-20", None, 3), ("2026-05-10", None, 2)], (2, True)),
        ([("2026-06-01", None, 2)], (None, False)),
        ([("2026-03-01", None, 1), ("2026-04-01", "2026-04-30", 2)], (1, False)),
        ([("2026-04-01", None, None)], (None, False)),
    ],
)
def test_standard_of_the_month(rows, expected):
    assert standard_at(revisions(*rows), date(2026, 5, 1)) == expected


def test_past_months_are_compared_with_the_standard_at_that_time(client):
    code = sample_data.standard_rows()[0]["code"]
    data = page(keyword=code, name=DATED)
    item = next(row for row in data["rows"] if row.key == (code,))
    old, new = item.cells[0].standard, item.cells[-1].standard
    assert data["dated"] and old < new == item.standard
    assert [cell.standard for cell in item.cells] == [old] * 3 + [new] * 3
    assert [cell.revised for cell in item.cells] == [False] * 3 + [True] + [False] * 2
    assert not any(cell.partial for cell in item.cells)
    for cell in item.cells:
        assert float(cell.difference) == pytest.approx(float((cell.value / cell.standard - 1) * 100), abs=0.06)
    # 標準原単位の表と、最後の版を変えても、過去の月は変わらない。
    sql(f"UPDATE smp_unit_standards SET standard_qty = 99 WHERE code = '{code}'")
    sql(f"INSERT INTO smp_unit_standard_revisions (standard_code, valid_from, standard_qty, version) VALUES ('{code}', '2026-10-15', 99, 1)")
    after = row(code, name=DATED)
    assert [cell.standard for cell in after.cells] == [cell.standard for cell in item.cells]
    assert [cell.partial for cell in after.cells] == [False] * 5 + [True]
    assert after.chart["standards"][0] == float(old) and after.chart["partial"][-1] is True
    login(client, "viewer")
    body = client.get(f"/trends?view={view_id(DATED)}&q={code}").text
    assert "その月の初日に有効な" in body and ">改</span>" in body and ">途中</span>" in body
    lines = client.get(f"/trends/{view_id(DATED)}/export?q={code}").content.decode("utf-8-sig").splitlines()
    assert lines[0].endswith("2026-10,標準原単位 2026-05,標準原単位 2026-06,標準原単位 2026-07,標準原単位 2026-08,標準原単位 2026-09,標準原単位 2026-10")
    assert Decimal(lines[1].split(",")[-1]) == new and Decimal(lines[1].split(",")[-6]) == old


def test_months_before_the_first_standard_are_not_compared():
    code = sample_data.standard_rows()[1]["code"]
    sql(f"UPDATE smp_unit_standard_revisions SET valid_from = '2026-07-01' WHERE standard_code = '{code}'")
    cells = row(code, name=DATED).cells
    assert [cell.standard is None for cell in cells] == [True, True] + [False] * 4
    assert all(cell.difference is None and not cell.level for cell in cells[:2])
    assert not any(cell.revised for cell in cells)


def test_hidden_period_columns_hide_the_standard():
    with SessionLocal() as db:
        db.execute(update(DataPermission).where(DataPermission.table_id == table_id("smp_unit_standard_revisions")).values(visible_columns=["standard_code", "standard_qty"]))
        db.commit()
    data = page(login_id="viewer", name=DATED)
    assert data["standard_label"] == "" and all(cell.standard is None for item in data["rows"] for cell in item.cells)


def test_period_settings_can_be_added_changed_and_removed(client):
    headers, _ = login(client)
    assert client.post("/trends", data=form(headers, **PERIOD), follow_redirects=False).status_code == 303
    created = view_id("試し")
    assert 'value="valid_from" selected' in client.get(f"/trends/{created}/edit").text
    removed = form(headers, **PERIOD) | {
        "standard_from": "", "standard_table": "smp_unit_standards", "standard_key": "code", "version": "1",
    }
    assert client.post(f"/trends/{created}", data=removed, follow_redirects=False).status_code == 303
    with SessionLocal() as db:
        assert db.get(TrendStandardPeriod, created) is None
        log = db.scalar(select(AuditLog).where(AuditLog.entity_type == "trend_view", AuditLog.operation == "UPDATE", AuditLog.entity_id == created))
        assert (log.before_data["standard_from"], log.after_data["standard_from"]) == ("valid_from", None)
    assert not page(name="試し")["dated"]
    added = form(headers, **PERIOD, version="2")
    assert client.post(f"/trends/{created}", data=added, follow_redirects=False).status_code == 303
    assert page(name="試し")["dated"]
    # 比べるのをやめると、期間の設定も消える。
    stopped = form(headers, row_columns=["standard_code"], version="3")
    assert client.post(f"/trends/{created}", data=stopped, follow_redirects=False).status_code == 303
    with SessionLocal() as db:
        assert db.get(TrendStandardPeriod, created) is None
