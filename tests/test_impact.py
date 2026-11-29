import pytest
from sqlalchemy import select, text

from app.database import SessionLocal
from app.models.audit_log import AuditLog
from app.models.data_permission import DataPermission
from app.models.user import User
from app.services import data_editor_violations
from conftest import login
from test_aggregate_rules import CAP, TOTAL, activate, sheets  # noqa: F401
from test_violations import AMOUNT, open_rows, set_cap


def impact(client, headers, sheets, table, values, row=None, expected=200):  # noqa: F811
    response = client.post(
        f"/api/data-editor/tables/{sheets[table]}/impact", headers=headers,
        json={"rows": [{"key": None if row is None else {"id": row}, "values": values}]},
    )
    assert response.status_code == expected, response.text
    return response.json()["impact"] if expected == 200 else None


def brief(entries):
    return [(entry["table"], entry["count"], entry["samples"]) for entry in entries]


def snapshot():
    with SessionLocal() as db:
        return [
            db.execute(text(f"SELECT * FROM {name} ORDER BY id")).all() for name in ("t_budgets", "t_allocs")
        ] + [db.scalars(select(AuditLog.id)).all(), open_rows()]


def test_lookup_change_shows_rows_that_would_break(client, sheets):  # noqa: F811
    headers, _ = login(client)
    activate(client, headers, sheets, terms=(AMOUNT,))
    before = snapshot()
    result = impact(client, headers, sheets, "t_budgets", {"cap": 50}, 1)
    assert brief(result) == [("配分", 1, ["1"])]
    assert result[0]["too_many"] is False and result[0]["rule"]
    assert brief(impact(client, headers, sheets, "t_budgets", {"cap": 20}, 1)) == [("配分", 2, ["1", "2"])]
    # 合う変更と、判定に関係しない列の変更では知らせない。
    assert impact(client, headers, sheets, "t_budgets", {"cap": 60}, 1) == []
    assert impact(client, headers, sheets, "t_budgets", {"code": "B1"}, 1) == []
    # 何も変えない。
    assert snapshot() == before


def test_rows_already_in_violation_are_not_counted(client, sheets):  # noqa: F811
    headers, _ = login(client)
    activate(client, headers, sheets, terms=(AMOUNT,))
    set_cap(client, headers, sheets, 50, 1)
    assert [row[1] for row in open_rows()] == [1]
    assert brief(impact(client, headers, sheets, "t_budgets", {"cap": 20}, 1)) == [("配分", 1, ["2"])]
    assert impact(client, headers, sheets, "t_budgets", {"cap": 45}, 1) == []


def test_totals_of_other_tables_and_siblings(client, sheets):  # noqa: F811
    headers, _ = login(client)
    total = TOTAL | {"conditions": [{"column": "budget", "kind": "column", "value": "code"}]}
    activate(
        client, headers, sheets, table="t_budgets", column="cap",
        terms=({"kind": "column", "value": "cap"}, {"operator": "-", **total}),
        low={"kind": "number", "value": "0"}, high=None,
    )
    # 登録する行が、親の表の行を合わなくする。
    assert brief(impact(client, headers, sheets, "t_allocs", {"budget": "B1", "state": "案", "amount": 11})) == [("予算表", 1, ["1"])]
    assert impact(client, headers, sheets, "t_allocs", {"budget": "B1", "state": "案", "amount": 10}) == []
    # 同じ表の合計: 移した後に残る行。保存する行そのものは含めない。
    activate(
        client, headers, sheets, low={"kind": "number", "value": "80"}, high={"kind": "number", "value": "999"}, terms=(TOTAL,),
    )
    result = impact(client, headers, sheets, "t_allocs", {"amount": 20}, 1)
    assert brief(result) == []  # 保存する行が合わず、保存できない。
    with SessionLocal() as db:
        db.execute(text("UPDATE t_budgets SET cap = 1000"))
        db.execute(text("UPDATE t_allocs SET amount = 100 WHERE id = 3"))
        db.commit()
    assert brief(impact(client, headers, sheets, "t_allocs", {"budget": "B2"}, 1)) == [("配分", 1, ["2"])]


def test_rows_that_cannot_be_saved_show_no_impact(client, sheets):  # noqa: F811
    headers, _ = login(client)
    activate(client, headers, sheets, terms=(AMOUNT,))
    before = snapshot()
    assert impact(client, headers, sheets, "t_budgets", {"cap": "abc"}, 1) == []
    assert impact(client, headers, sheets, "t_budgets", {"code": "B2", "cap": 1}, 1) == []
    assert impact(client, headers, sheets, "t_budgets", {"cap": 1}, 999) == []
    assert impact(client, headers, sheets, "t_allocs", {"amount": 1}, 1) == []
    assert snapshot() == before


def test_many_rows_are_not_counted(client, sheets, monkeypatch):  # noqa: F811
    headers, _ = login(client)
    activate(client, headers, sheets, terms=(AMOUNT,))
    monkeypatch.setattr(data_editor_violations, "IMMEDIATE_ROW_LIMIT", 1)
    result = impact(client, headers, sheets, "t_budgets", {"cap": 1}, 1)
    assert [(entry["too_many"], entry["count"]) for entry in result] == [(True, None)]


def test_impact_needs_edit_permission_and_hides_unreadable_tables(client, sheets):  # noqa: F811
    headers, _ = login(client)
    activate(client, headers, sheets, terms=(AMOUNT,))
    assert client.post(f"/api/data-editor/tables/{sheets['t_budgets']}/impact", json={"rows": []}).status_code == 403
    with SessionLocal() as db:
        viewer = db.scalar(select(User).where(User.login_id == "viewer"))
        db.add(
            DataPermission(
                user_id=viewer.id, table_id=sheets["t_budgets"], can_view=True, can_edit=True,
                visible_columns=["id", "code", "cap"], editable_columns=["cap"],
            )
        )
        db.commit()
        user_id = viewer.id
    viewer_headers, _ = login(client, "viewer")
    assert impact(client, viewer_headers, sheets, "t_budgets", {"cap": 1}, 1) == [{"hidden": True}]
    assert client.get(f"/api/data-editor/tables/{sheets['t_budgets']}").json()["has_dependents"] is True
    impact(client, viewer_headers, sheets, "t_allocs", {"amount": 1}, 1, expected=403)
    with SessionLocal() as db:
        db.add(
            DataPermission(
                user_id=user_id, table_id=sheets["t_allocs"], can_view=True, can_edit=False,
                visible_columns=["id", "budget"], editable_columns=[],
            )
        )
        db.commit()
    # 対象の列が見えなければ、件数も示さない。
    assert impact(client, viewer_headers, sheets, "t_budgets", {"cap": 1}, 1) == [{"hidden": True}]


def test_tables_without_dependent_rules(client, sheets):  # noqa: F811
    headers, _ = login(client)
    for table in ("t_budgets", "t_allocs"):
        assert client.get(f"/api/data-editor/tables/{sheets[table]}").json()["has_dependents"] is False
        assert impact(client, headers, sheets, table, {}, 1) == []
    activate(client, headers, sheets, terms=(AMOUNT,))
    assert client.get(f"/api/data-editor/tables/{sheets['t_budgets']}").json()["has_dependents"] is True
    assert client.get(f"/api/data-editor/tables/{sheets['t_allocs']}").json()["has_dependents"] is False


@pytest.mark.parametrize(("cap", "expected"), [(20, [("配分", 2, ["1", "2"])]), (60, [])])
def test_csv_preview_shows_impact(client, sheets, cap, expected):  # noqa: F811
    headers, _ = login(client)
    activate(client, headers, sheets, terms=(AMOUNT,))
    before = snapshot()
    response = client.post(
        f"/api/data-editor/tables/{sheets['t_budgets']}/import?dry_run=true", headers=headers,
        files={"file": ("a.csv", f"id,code,cap,version\n1,B1,{cap},1\n", "text/csv")},
    ).json()
    assert response["errors"] == []
    assert brief(response["impact"]) == expected
    assert snapshot() == before
