from datetime import timedelta

import pytest
from sqlalchemy import select, text, update

from app.database import SessionLocal
from app.models.data_permission import DataPermission
from app.models.input_rule_violation import InputRuleCheck, InputRuleViolation
from app.models.managed_table import ManagedTable
from app.models.user import User
from app.recheck_rules import main as recheck_all
from app.services import data_editor_violations, input_rule_service
from app.services.data_editor_violations import utcnow
from app.services.rule_recheck import prune_resolved, recheck_next
from conftest import login
from test_aggregate_rules import CAP, TOTAL, activate, create, latest, post, put, sheets  # noqa: F401
from test_input_rules import get_rule, set_status

AMOUNT = {"kind": "column", "value": "amount"}


def open_rows(rule_id=None):
    with SessionLocal() as db:
        stmt = select(InputRuleViolation).where(InputRuleViolation.resolved_at.is_(None))
        if rule_id:
            stmt = stmt.where(InputRuleViolation.rule_id == rule_id)
        return sorted(
            (row.rule_id, row.row_key["id"], row.cause, row.result) for row in db.scalars(stmt)
        )


def set_cap(client, headers, sheets, cap, version, row=1):  # noqa: F811
    response = put(client, headers, sheets, row, {"cap": cap}, version=version, table="t_budgets")
    assert response.status_code == 200, response.text


def test_lookup_change_is_detected_and_resolved(client, sheets):  # noqa: F811
    headers, _ = login(client)
    rule = activate(client, headers, sheets, terms=(AMOUNT,))  # 各行の金額 <= 予算表の上限
    assert open_rows() == []

    set_cap(client, headers, sheets, 50, 1)
    assert open_rows() == [(rule.id, 1, "reference_change", "60")]
    # 上限と関係ない列の変更では、判定しない。
    assert put(client, headers, sheets, 1, {"code": "B1"}, version=2, table="t_budgets").status_code == 200
    set_cap(client, headers, sheets, 20, 3)
    assert [row[1] for row in open_rows()] == [1, 2]
    # 参照先を戻すと、自動で解消する。
    set_cap(client, headers, sheets, 40, 4)
    assert [row[1] for row in open_rows()] == [1]
    # 行を直しても解消する。関係しない列の変更では残る。
    assert put(client, headers, sheets, 1, {"state": "案"}).status_code == 200
    assert [row[1] for row in open_rows()] == [1]
    assert put(client, headers, sheets, 1, {"amount": 40}, version=2).status_code == 200
    assert open_rows() == []


def test_key_change_of_referenced_row_is_detected(client, sheets):  # noqa: F811
    headers, _ = login(client)
    activate(client, headers, sheets, terms=(AMOUNT,), blank_as_zero="on")
    # 参照先のコードが変わると、元のコードを使う行は参照先を失う（0として計算）。
    assert put(client, headers, sheets, 1, {"code": "B9"}, table="t_budgets").status_code == 200
    assert [row[1] for row in open_rows()] == [1, 2]


def test_total_changes_are_detected_for_parent_and_sibling_rows(client, sheets):  # noqa: F811
    headers, _ = login(client)
    total = TOTAL | {"conditions": [{"column": "budget", "kind": "column", "value": "code"}]}
    parent = activate(
        client, headers, sheets, table="t_budgets", column="cap",
        terms=({"kind": "column", "value": "cap"}, {"operator": "-", **total}),
        low={"kind": "number", "value": "0"}, high=None,
    )
    assert create(client, headers, sheets, budget="B1", state="案", amount="11").status_code == 200
    assert open_rows() == [(parent.id, 1, "reference_change", "-1")]
    assert put(client, headers, sheets, 2, {"amount": 29}).status_code == 200
    assert open_rows() == []

    # 同じ表の合計: 行を移すと、元の単位に残った行の合計も判定する。
    sibling = activate(
        client, headers, sheets, low={"kind": "number", "value": "80"}, high={"kind": "number", "value": "999"},
        terms=(TOTAL,),
    )
    assert [row[1] for row in open_rows(sibling.id)] == [3]  # B2は40（有効化時）
    assert put(client, headers, sheets, 1, {"budget": "B2"}).status_code == 200
    assert [row[1] for row in open_rows(sibling.id)] == [2, 4]  # B2は100になり、B1は40に減った


def test_activation_records_existing_violations_and_stop_hides_them(client, sheets):  # noqa: F811
    headers, _ = login(client)
    rule = activate(client, headers, sheets, terms=(AMOUNT,), high={"kind": "number", "value": "50"})
    assert open_rows() == [(rule.id, 1, "activation", "60")]
    assert "見つけたときの計算結果: 60" in client.get("/violations").text
    page = client.get(f"/tables/{sheets['t_allocs']}").text
    assert f'href="/violations?rule_id={rule.id}">違反 1件' in page
    set_status(client, headers, get_rule(rule.id), "disabled")
    assert "違反している行はありません" in client.get("/violations").text
    # 再び有効にすると、直っていたものは解消される。
    with SessionLocal() as db:
        db.execute(text("UPDATE t_allocs SET amount = 10 WHERE id = 1"))
        db.commit()
    set_status(client, headers, get_rule(rule.id), "draft")
    set_status(client, headers, get_rule(rule.id), "active")
    assert open_rows() == []


def test_csv_import_and_revert_track_violations(client, sheets):  # noqa: F811
    headers, _ = login(client)
    activate(client, headers, sheets, terms=(AMOUNT,))
    content = "id,code,cap,version\n1,B1,10,1\n"

    def send(dry_run):
        return client.post(
            f"/api/data-editor/tables/{sheets['t_budgets']}/import?dry_run={dry_run}", headers=headers,
            files={"file": ("a.csv", content, "text/csv")},
        ).json()

    send("true")
    assert open_rows() == []
    assert send("false")["applied"] is True
    assert [row[1] for row in open_rows()] == [1, 2]
    logs = client.get("/api/audit-logs?scope=data&operation=IMPORT").json()["items"]
    assert client.post(f"/api/audit-logs/{logs[0]['id']}/revert", headers=headers).status_code == 200
    assert open_rows() == []


def test_rejected_save_leaves_no_violations(client, sheets):  # noqa: F811
    headers, _ = login(client)
    activate(client, headers, sheets, terms=(AMOUNT,))
    activate(client, headers, sheets, table="t_budgets", column="cap",
             terms=({"kind": "column", "value": "cap"},), low={"kind": "number", "value": "55"}, high=None)
    before = open_rows()
    assert put(client, headers, sheets, 1, {"cap": 50}, table="t_budgets").status_code == 422
    assert open_rows() == before


def test_large_impact_is_rechecked_later(client, sheets, monkeypatch):  # noqa: F811
    headers, _ = login(client)
    rule = activate(client, headers, sheets, terms=(AMOUNT,))
    monkeypatch.setattr(data_editor_violations, "IMMEDIATE_ROW_LIMIT", 1)
    set_cap(client, headers, sheets, 10, 1)
    assert open_rows() == []
    assert "まもなく自動で検査します" in client.get("/violations").text
    assert recheck_next() == rule.id
    assert [(row[1], row[2]) for row in open_rows()] == [(1, "recheck"), (2, "recheck")]
    assert recheck_next() is None
    assert "まもなく自動で検査します" not in client.get("/violations").text


def test_whole_table_total_judges_all_rows(client, sheets):  # noqa: F811
    headers, _ = login(client)
    whole = {"kind": "sum", "table": "t_allocs", "result": "amount"}
    activate(
        client, headers, sheets, table="t_budgets", column="cap",
        terms=({"kind": "column", "value": "cap"}, {"operator": "+", **whole}),
        high={"kind": "number", "value": "230"},
    )
    assert create(client, headers, sheets, state="案", amount="10").status_code == 200
    assert [row[1] for row in open_rows()] == [1]


def test_periodic_and_manual_recheck_find_direct_database_changes(client, sheets, capsys):  # noqa: F811
    headers, _ = login(client)
    rule = activate(client, headers, sheets, terms=(AMOUNT,))
    with SessionLocal() as db:
        db.execute(text("UPDATE t_allocs SET amount = 500 WHERE id = 2"))
        db.commit()
    assert recheck_next() is None
    with SessionLocal() as db:
        db.execute(update(InputRuleCheck).values(checked_at=utcnow() - timedelta(hours=25)))
        db.commit()
    assert recheck_next() == rule.id
    assert [row[1] for row in open_rows()] == [2]

    with SessionLocal() as db:
        db.execute(text("UPDATE t_allocs SET amount = 1 WHERE id = 2"))
        db.commit()
    response = client.post(f"/violations/recheck/{rule.id}", headers=headers | {"HX-Request": "true"})
    assert response.status_code == 200 and "showToast" in response.headers["hx-trigger"]
    assert open_rows() == []

    with SessionLocal() as db:
        db.execute(text("UPDATE t_allocs SET amount = 501 WHERE id = 2"))
        db.commit()
    recheck_all()
    assert "1件の入力ルールを検査しました" in capsys.readouterr().out
    assert [row[1] for row in open_rows()] == [2]


def test_recheck_failure_is_recorded_once(client, sheets):  # noqa: F811
    headers, _ = login(client)
    rule = activate(client, headers, sheets, terms=(AMOUNT,))
    with SessionLocal() as db:
        db.execute(text("ALTER TABLE t_allocs RENAME TO t_moved"))
        db.execute(update(InputRuleCheck).values(marked_at=utcnow() + timedelta(seconds=-1), checked_at=utcnow() - timedelta(days=1)))
        db.commit()
    assert recheck_next() == rule.id
    assert recheck_next() is None
    assert "検査できませんでした" in client.get("/violations").text
    with SessionLocal() as db:
        db.execute(text("ALTER TABLE t_moved RENAME TO t_allocs"))
        db.commit()


def test_too_many_violations_are_truncated(client, sheets, monkeypatch):  # noqa: F811
    headers, _ = login(client)
    monkeypatch.setattr(input_rule_service, "MAX_RECORDED_VIOLATIONS", 1)
    activate(client, headers, sheets, terms=(AMOUNT,), high={"kind": "number", "value": "1"})
    assert len(open_rows()) == 1
    assert "1件までを一覧に表示しています" in client.get("/violations").text


def test_reopened_violation_gets_new_detection(client, sheets):  # noqa: F811
    headers, _ = login(client)
    rule = activate(client, headers, sheets, terms=(AMOUNT,), high={"kind": "number", "value": "50"})
    assert put(client, headers, sheets, 1, {"amount": 5}).status_code == 200
    assert "解消した日時" in client.get("/violations?state=resolved").text
    with SessionLocal() as db:
        db.execute(text("UPDATE t_allocs SET amount = 70 WHERE id = 1"))
        db.commit()
    client.post(f"/violations/recheck/{rule.id}", headers=headers)
    assert open_rows() == [(rule.id, 1, "recheck", "70")]
    with SessionLocal() as db:
        assert len(db.scalars(select(InputRuleViolation)).all()) == 1
        db.execute(update(InputRuleViolation).values(resolved_at=utcnow() - timedelta(days=100)))
        db.commit()
    prune_resolved()
    with SessionLocal() as db:
        assert db.scalars(select(InputRuleViolation)).all() == []


def grant(table_id, visible):
    with SessionLocal() as db:
        viewer = db.scalar(select(User.id).where(User.login_id == "viewer"))
        db.add(DataPermission(
            user_id=viewer, table_id=table_id, can_view=True, can_edit=False,
            visible_columns=visible, editable_columns=[],
        ))
        db.commit()


@pytest.mark.parametrize("visible", [None, ["id", "budget"], ["id", "amount"]])
def test_violations_follow_permissions(client, sheets, visible):  # noqa: F811
    headers, _ = login(client)
    rule = activate(client, headers, sheets, terms=(AMOUNT,), high={"kind": "number", "value": "50"})
    url = f"/api/data-editor/tables/{sheets['t_allocs']}"
    data = client.get(url).json()
    assert data["violation_count"] == 1
    assert data["rows"][0]["__violations"] == {"amount": rule.message}
    assert "__violations" not in data["rows"][1]
    assert "__violations" not in client.get(f"{url}/export").text

    if visible:
        grant(sheets["t_allocs"], visible)
    headers, _ = login(client, "viewer")
    page = client.get("/violations").text
    allowed = bool(visible) and "amount" in visible
    assert (rule.message in page) is allowed
    assert "計算結果: 60" not in page and "今すぐ検査" not in page
    assert client.post(f"/violations/recheck/{rule.id}", headers=headers).status_code == 403
    if visible:
        data = client.get(url).json()
        assert data["violation_count"] == (1 if allowed else 0)
        assert ("__violations" in data["rows"][0]) is allowed
    for path in (f"/violations?rule_id={rule.id}", f"/violations?table_id={sheets['t_allocs']}", "/violations?state=resolved"):
        text_ = client.get(path).text
        assert (rule.message in text_) is (allowed and "resolved" not in path)


def test_page_links_to_row_and_paginates(client, sheets, monkeypatch):  # noqa: F811
    headers, _ = login(client)
    activate(client, headers, sheets, terms=(AMOUNT,), high={"kind": "number", "value": "1"})
    page = client.get("/violations").text
    assert f"/data-editor?table={sheets['t_allocs']}&amp;row=%7B%22id%22%3A+1%7D" in page
    monkeypatch.setattr("app.services.violation_service.PAGE_SIZE", 2)
    assert "1 / 2（3件）" in client.get("/violations").text
    assert "2 / 2（3件）" in client.get("/violations?page=9").text


def test_inactive_table_is_excluded(client, sheets):  # noqa: F811
    headers, _ = login(client)
    rule = activate(client, headers, sheets, terms=(AMOUNT,), high={"kind": "number", "value": "50"})
    with SessionLocal() as db:
        db.execute(update(ManagedTable).where(ManagedTable.id == sheets["t_allocs"]).values(is_active=False))
        db.execute(update(InputRuleCheck).values(checked_at=None))
        db.commit()
    assert rule.message not in client.get("/violations").text
    assert recheck_next() is None
