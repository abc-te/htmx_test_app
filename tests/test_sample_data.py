from pathlib import Path

import pytest
from sqlalchemy import select, text

from app import sample_data
from app.config import settings
from app.database import SessionLocal
from app.models.input_rule_violation import InputRuleViolation
from app.models.managed_table import ManagedTable
from app.models.user import User
from conftest import login

SAMPLES = Path(__file__).resolve().parents[1] / "samples"


@pytest.fixture
def sample():
    counts = sample_data.create()
    yield counts
    with SessionLocal() as db:
        sample_data.metadata.drop_all(bind=db.connection())
        db.commit()


def table_id(name):
    with SessionLocal() as db:
        return db.scalar(select(ManagedTable.id).where(ManagedTable.physical_table_name == name))


def send(client, headers, table, file_name, dry_run=True):
    response = client.post(
        f"/api/data-editor/tables/{table_id(table)}/import?dry_run={str(dry_run).lower()}", headers=headers,
        files={"file": (file_name, (SAMPLES / file_name).read_bytes(), "text/csv")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_sample_is_complete_and_repeatable(client, sample):
    assert sample == {
        "smp_items": 20, "smp_resources": 8, "smp_unit_standards": 80, "smp_unit_actuals": 480, "violations": 17,
    }
    assert sample_data.actual_rows() == sample_data.actual_rows()
    with pytest.raises(RuntimeError, match="既に存在"):
        sample_data.create()
    assert sample_data.create(replace=True) == sample
    login(client)
    for name in sample_data.TABLE_NAMES:
        page = client.get(f"/api/data-editor/tables/{table_id(name)}?page_size=200").json()
        assert page["total"] == sample[name]
        assert all("#CALC!" not in row.values() for row in page["rows"])
    rows = client.get(f"/api/data-editor/tables/{table_id('smp_unit_actuals')}?page_size=200").json()["rows"]
    assert {"標準内", "超過"} <= {row["judgement"] for row in rows}
    assert "違反" in client.get("/violations").text
    assert "【サンプル】拠点別" in client.get(f"/tables/{table_id('smp_unit_standards')}").text


def test_violations_match_the_intended_rows(client, sample):
    with SessionLocal() as db:
        found = {}
        for row in db.scalars(select(InputRuleViolation)):
            found.setdefault(row.rule_id, set()).add(row.row_key["id"])
    over_standard = {month * 80 + index + 1 for month, index in sample_data.OVER_STANDARD}
    assert over_standard in found.values()
    assert sorted(len(ids) for ids in found.values()) == [7, 10]


def test_viewer_sees_only_permitted_columns(client, sample):
    login(client, "viewer")
    resources = client.get(f"/api/data-editor/tables/{table_id('smp_resources')}").json()
    assert resources["can_edit"] is False
    assert "price" not in resources["rows"][0]
    standards = client.get(f"/api/data-editor/tables/{table_id('smp_unit_standards')}").json()
    assert standards["rows"][0]["standard_cost"] == "（閲覧権限なし）"
    assert client.get(f"/api/data-editor/tables/{table_id('smp_unit_actuals')}").json()["can_edit"] is True


def test_csv_samples_show_the_documented_results(client, sample):
    headers, _ = login(client)
    valid = send(client, headers, "smp_unit_actuals", "actuals_ok.csv")
    assert (valid["errors"], valid["insert_count"]) == ([], 8)
    invalid = send(client, headers, "smp_unit_actuals", "actuals_input_errors.csv")
    assert [item["line"] for item in invalid["errors"]] == [2, 3, 4, 5]
    broken = send(client, headers, "smp_unit_actuals", "actuals_rule_errors.csv")
    assert [(item["line"], list(item["fields"])) for item in broken["errors"]] == [(2, ["used_qty"]), (4, ["output_qty"])]
    impact = send(client, headers, "smp_unit_standards", "standards_update.csv")
    assert impact["errors"] == [] and impact["update_count"] == 2
    assert [(entry["rule"], entry["count"] > 0) for entry in impact["impact"]] == [("標準の1.2倍以下", True)]
    assert send(client, headers, "smp_unit_actuals", "actuals_ok.csv", dry_run=False)["applied"]


def test_drop_removes_only_the_sample(client, sample):
    with SessionLocal() as db:
        db.add(ManagedTable(
            schema_name="public", physical_table_name="keep_me", logical_table_name="残す", status="draft", is_active=True, version=1,
        ))
        db.commit()
    sample_data.drop()
    with SessionLocal() as db:
        assert db.scalars(select(ManagedTable.physical_table_name)).all() == ["keep_me"]
        assert sample_data.existing_tables(db) == []
        assert db.scalars(select(InputRuleViolation.id)).all() == []
    sample_data.drop()


def test_tables_made_by_others_are_never_removed(client):
    with SessionLocal() as db:
        db.execute(text("CREATE TABLE smp_items (id INTEGER PRIMARY KEY, mine TEXT)"))
        db.commit()
    try:
        for action in (lambda: sample_data.create(replace=True), sample_data.drop):
            with pytest.raises(RuntimeError, match="削除しません"):
                action()
        with SessionLocal() as db:
            db.execute(text("SELECT mine FROM smp_items"))
    finally:
        with SessionLocal() as db:
            db.execute(text("DROP TABLE smp_items"))
            db.commit()


def test_sample_needs_an_admin_and_never_runs_in_production(client, monkeypatch):
    monkeypatch.setattr(sample_data, "settings", type("S", (), {"app_env": "production"})())
    for action in (sample_data.create, sample_data.drop):
        with pytest.raises(RuntimeError, match="本番環境"):
            action()
    monkeypatch.setattr(sample_data, "settings", settings)
    with SessionLocal() as db:
        db.query(User).filter(User.role == "admin").update({"is_active": False})
        db.commit()
    with pytest.raises(RuntimeError, match="管理者"):
        sample_data.create()
