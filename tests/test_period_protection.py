from datetime import date

import pytest
from sqlalchemy import select, text, update

from app import sample_data
from app.database import SessionLocal
from app.models.audit_log import AuditLog
from app.models.data_permission import DataPermission
from app.models.managed_table_period import ManagedTablePeriod, ManagedTablePeriodProtection, PeriodCorrection
from app.services import data_editor_protection
from app.services.data_editor_protection import first_affected_day
from conftest import login
from test_sample_data import sample, table_id  # noqa: F401

pytestmark = pytest.mark.usefixtures("sample")
REVISIONS = "smp_unit_standard_revisions"
CODE = sample_data.standard_rows()[0]["code"]
REASON = "入力の誤り"


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(data_editor_protection, "business_today", lambda: date(2026, 8, 20))


def rows():
    with SessionLocal() as db:
        return db.execute(text(f"SELECT * FROM {REVISIONS} WHERE standard_code = '{CODE}' ORDER BY valid_from")).mappings().all()


def corrections():
    with SessionLocal() as db:
        return [
            (log.operation, row.affected_from.isoformat(), row.reason)
            for row, log in db.execute(
                select(PeriodCorrection, AuditLog).join(AuditLog, AuditLog.id == PeriodCorrection.audit_log_id).order_by(AuditLog.id)
            )
        ]


def add(client, headers, start, reason=None, quantity="1"):
    body = {"values": {"standard_code": CODE, "valid_from": start, "standard_qty": quantity}}
    return client.post(
        f"/api/data-editor/tables/{table_id(REVISIONS)}/rows", headers=headers,
        json=body | ({} if reason is None else {"reason": reason}),
    )


def change(client, headers, row, reason=None, **values):
    return client.put(
        f"/api/data-editor/tables/{table_id(REVISIONS)}/rows", headers=headers,
        json={"key": {"id": row["id"]}, "version": row["version"], "values": values} | ({} if reason is None else {"reason": reason}),
    )


def allow_viewer():
    with SessionLocal() as db:
        db.execute(update(DataPermission).where(DataPermission.table_id == table_id(REVISIONS)).values(
            can_edit=True, editable_columns=["standard_code", "valid_from", "standard_qty", "reason"]
        ))
        db.commit()


def send_csv(client, headers, lines, dry_run, reason=None):
    content = "\n".join(["id,standard_code,valid_from,standard_qty,version", *lines]).encode()
    return client.post(
        f"/api/data-editor/tables/{table_id(REVISIONS)}/import?dry_run={str(dry_run).lower()}", headers=headers,
        files={"file": ("a.csv", content, "text/csv")}, data={} if reason is None else {"reason": reason},
    )


# ---- 影響する最初の日

def version(start="2026-04-01", end=None, value=1, key="A", note=""):
    return {"k": key, "s": date.fromisoformat(start) if start else None, "e": date.fromisoformat(end) if end else None, "v": value, "n": note}


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (None, version("2026-05-01"), "2026-05-01"),
        (None, version(None), None),
        (None, version("2026-05-01", "2026-04-01"), None),                  # 有効な日がない
        (version(), version(value=2), "2026-04-01"),
        (version(), version(key="B"), "2026-04-01"),
        (version(), version(note="備考"), None),
        (version(), version("2026-06-01"), "2026-04-01"),
        (version("2026-06-01"), version("2026-04-01"), "2026-04-01"),
        (version(), version(end="2026-07-31"), "2026-08-01"),               # 終わらせる: 翌日から変わる
        (version(end="2026-07-31"), version(), "2026-08-01"),
        (version(end="2026-07-31"), version(end="2026-06-30"), "2026-07-01"),
        (version(), version(None), "2026-04-01"),
        (version(None), version(), "2026-04-01"),
        (version("2026-09-01"), version("2026-10-01", value=3), "2026-09-01"),
    ],
)
def test_first_affected_day(before, after, expected):
    setting = ManagedTablePeriod(table_id=1, key_columns=["k"], from_column="s", to_column="e", version=1)
    day = first_affected_day(before, after, setting, {"v"})
    assert (day.isoformat() if day else None) == expected


# ---- 追加と変更

def test_versions_from_today_can_be_added_and_changed_freely(client):
    headers, _ = login(client)
    assert add(client, headers, "2026-08-20").status_code == 200
    row = rows()[-1]
    assert change(client, headers, row, valid_from="2026-09-01").status_code == 200
    assert change(client, headers, rows()[-1], standard_qty="5").status_code == 200
    assert corrections() == []


def test_past_versions_need_a_reason_from_an_admin(client):
    headers, _ = login(client)
    row = rows()[0]
    for response in (add(client, headers, "2026-08-19"), change(client, headers, row, standard_qty="5"), change(client, headers, row, "  ", standard_qty="5")):
        assert response.status_code == 422, response.text
        assert "訂正の理由" in response.json()["detail"]["message"]
    detail = change(client, headers, row, standard_qty="5").json()["detail"]
    assert detail["correction"] == {"from": "2026-04-01", "rows": [{"table": "【サンプル】原単位実績", "count": 4}]}
    assert rows()[0]["standard_qty"] == row["standard_qty"] and len(rows()) == 2
    assert change(client, headers, row, "あ" * 501, standard_qty="5").status_code == 422
    assert corrections() == []

    assert change(client, headers, row, f" {REASON} ", standard_qty="5").status_code == 200
    assert add(client, headers, "2026-06-01", REASON).status_code == 200
    assert corrections() == [("UPDATE", "2026-04-01", REASON), ("INSERT", "2026-06-01", REASON)]
    item = next(item for item in client.get("/api/audit-logs").json()["items"] if item["operation"] == "UPDATE" and item["correction"])
    assert item["correction"] == {"reason": REASON, "from": "2026-04-01"}


def test_notes_of_past_versions_can_be_changed(client):
    headers, _ = login(client)
    response = client.put(
        f"/api/data-editor/tables/{table_id(REVISIONS)}/rows", headers=headers,
        json={"key": {"id": rows()[0]["id"]}, "version": rows()[0]["version"], "values": {"reason": "補足"}},
    )
    assert response.status_code == 200 and rows()[0]["reason"] == "補足"
    assert corrections() == []


def test_moving_the_start_into_the_past_is_refused(client):
    headers, _ = login(client)
    assert add(client, headers, "2026-10-01").status_code == 200
    assert change(client, headers, rows()[-1], valid_from="2026-08-10").status_code == 422
    # 始まっている版を、将来へずらすことも過去を変える。
    assert change(client, headers, rows()[0], valid_from="2026-12-01").status_code == 422


def test_other_users_cannot_correct_even_with_a_reason(client):
    allow_viewer()
    headers, _ = login(client, "viewer")
    for response in (add(client, headers, "2026-06-01", REASON), change(client, headers, rows()[0], REASON, standard_qty="5")):
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert "管理者に依頼" in detail["message"] and "correction" not in detail
    assert len(rows()) == 2 and corrections() == []
    assert add(client, headers, "2026-09-01").status_code == 200


def test_correction_counts_only_rows_that_can_change(client):
    headers, _ = login(client)
    # 8月からの版を直すと、8月の実績だけが変わる（9月以降はまだ来ていない）。
    detail = change(client, headers, rows()[1], standard_qty="5").json()["detail"]
    assert detail["correction"] == {"from": "2026-08-01", "rows": [{"table": "【サンプル】原単位実績", "count": 1}]}
    detail = add(client, headers, "2026-06-15").json()["detail"]
    assert detail["correction"]["rows"][0]["count"] == 2  # 7月と8月


# ---- CSV、取り消し

def test_csv_shows_the_correction_and_needs_a_reason(client):
    headers, _ = login(client)
    first = rows()[0]
    lines = [f"{first['id']},{CODE},2026-04-01,7,{first['version']}", f",{CODE},2026-11-01,8,"]
    preview = send_csv(client, headers, lines, True).json()
    assert preview["errors"] == []
    assert preview["correction"] == {"from": "2026-04-01", "rows": [{"table": "【サンプル】原単位実績", "count": 4}], "count": 1}
    refused = send_csv(client, headers, lines, False)
    assert refused.status_code == 422 and "訂正の理由" in refused.json()["detail"]["message"]
    assert len(rows()) == 2
    assert send_csv(client, headers, lines, False, REASON).json()["applied"] is True
    assert corrections() == [("IMPORT", "2026-04-01", REASON)]
    future = send_csv(client, headers, [f",{CODE},2026-12-01,8,"], False).json()
    assert future["applied"] is True and "correction" not in future


def test_csv_of_other_users_shows_the_refused_lines(client):
    allow_viewer()
    headers, _ = login(client, "viewer")
    lines = [f",{CODE},2026-11-01,8,", f",{CODE},2026-05-01,8,"]
    for dry_run in (True, False):
        result = send_csv(client, headers, lines, dry_run, REASON).json()
        assert [item["line"] for item in result["errors"]] == [3] and "管理者に依頼" in result["errors"][0]["message"]
    assert len(rows()) == 2


def test_reverting_a_correction_also_needs_a_reason(client):
    headers, _ = login(client)
    assert change(client, headers, rows()[0], REASON, standard_qty="5").status_code == 200
    with SessionLocal() as db:
        audit = db.scalar(select(AuditLog.id).where(AuditLog.operation == "UPDATE", AuditLog.entity_type.like("data:%")))
    url = f"/api/audit-logs/{audit}/revert"
    refused = client.post(url, headers=headers)
    assert refused.status_code == 422 and refused.json()["detail"]["correction"]["from"] == "2026-04-01"
    assert client.post(url, headers=headers, json={"reason": "戻す"}).status_code == 200
    assert corrections()[-1] == ("REVERT", "2026-04-01", "戻す")


# ---- 設定

def test_protection_can_be_switched_by_admins_and_is_recorded(client):
    headers, _ = login(client)
    url = f"/tables/{table_id(REVISIONS)}/period"
    assert 'name="protected" checked' in client.get(url).text
    assert "理由を付けたときだけ直せます" in client.get(f"/tables/{table_id(REVISIONS)}").text
    page = client.get(f"/api/data-editor/tables/{table_id(REVISIONS)}").json()
    assert page["period_protected"] is True
    form = {"csrf_token": headers["X-CSRF-Token"], "key_columns": ["standard_code"], "from_column": "valid_from"}
    assert client.post(url, data=form | {"version": "1"}, follow_redirects=False).status_code == 303
    assert add(client, headers, "2026-06-01").status_code == 200
    assert client.post(url, data=form | {"version": "2", "protected": "on"}, follow_redirects=False).status_code == 303
    assert add(client, headers, "2026-07-01").status_code == 422
    with SessionLocal() as db:
        log = db.scalars(select(AuditLog).where(AuditLog.entity_type == "table_period").order_by(AuditLog.id)).all()[1]
        assert (log.before_data["protected"], log.after_data["protected"]) == (True, False)
    assert 'name="protected" checked' in client.get(f"/tables/{table_id('smp_unit_actuals')}/period").text


def test_removing_the_settings_removes_the_protection(client):
    headers, _ = login(client)
    with SessionLocal() as db:
        db.execute(text("DELETE FROM managed_columns WHERE physical_column_name LIKE '%_then'"))
        db.commit()
    response = client.post(
        f"/tables/{table_id(REVISIONS)}/period/delete",
        data={"csrf_token": headers["X-CSRF-Token"], "version": "1"}, follow_redirects=False,
    )
    assert response.status_code == 303
    with SessionLocal() as db:
        assert db.get(ManagedTablePeriodProtection, table_id(REVISIONS)) is None
    assert add(client, headers, "2026-06-01").status_code == 200


def test_tables_without_protection_are_not_affected(client):
    headers, _ = login(client)
    page = client.get(f"/api/data-editor/tables/{table_id('smp_items')}").json()
    assert page["period_protected"] is False
    row = page["rows"][0]
    response = client.put(
        f"/api/data-editor/tables/{table_id('smp_items')}/rows", headers=headers,
        json={"key": {"id": row["id"]}, "version": row["version"], "values": {"name": "名前"}},
    )
    assert response.status_code == 200


def test_sample_protection_is_added_to_existing_settings():
    with SessionLocal() as db:
        db.execute(text("DELETE FROM managed_table_period_protections"))
        db.commit()
    assert sample_data.add_rules()["適用期間"] == 1
    assert not any(sample_data.add_rules().values())


def test_business_date_uses_the_configured_offset(monkeypatch):
    monkeypatch.undo()
    from datetime import datetime, timedelta, timezone

    expected = (datetime.now(timezone.utc) + timedelta(hours=9)).date()
    assert abs((data_editor_protection.business_today() - expected).days) <= 1
