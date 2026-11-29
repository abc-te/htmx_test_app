import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from ipaddress import ip_address
from uuid import UUID

import pytest
from fastapi import HTTPException
from sqlalchemy import Column, Integer, MetaData, Table, Time, Uuid, select, text

from app.database import SessionLocal
from app.models.audit_log import AuditLog
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.services.data_editor_service import DataEditorService
from app.services.formula_engine import evaluate_formula
from conftest import login

KEY = UUID("0b6a3f0e-5b0f-4b44-8a3c-3f1f0a5c9d11")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None), (True, True), (3, 3), ("x", "x"), (1.5, 1.5), (float("nan"), "nan"),
        (Decimal("1.50"), "1.50"), (date(2026, 1, 2), "2026-01-02"), (datetime(2026, 1, 2, 3, 4), "2026-01-02T03:04:00"),
        (time(9, 30), "09:30:00"), (KEY, str(KEY)), (timedelta(hours=1), "1:00:00"), (b"\x01\xff", "01ff"),
        (ip_address("10.0.0.1"), "10.0.0.1"), ([Decimal("1.0"), KEY], ["1.0", str(KEY)]), ({"a": time(1)}, {"a": "01:00:00"}),
    ],
)
def test_every_value_can_be_sent_and_recorded(value, expected):
    result = DataEditorService._json_value(value)
    assert result == expected
    json.dumps(result, allow_nan=False)


def test_text_is_converted_to_the_column_type():
    service = DataEditorService(None)
    key, at = Column("k", Uuid), Column("t", Time)
    assert service._coerce(key, str(KEY).upper()) == KEY
    assert service._coerce(at, "09:30") == time(9, 30)
    assert service._coerce(at, "") is None
    for column in (key, at):
        with pytest.raises(ValueError, match="データ型が正しくありません"):
            service._coerce(column, "x")


def test_uuid_keys_from_the_browser_are_checked():
    table = Table("t", MetaData(), Column("k", Uuid, primary_key=True), Column("n", Integer))
    DataEditorService._key_clause(table, ["k"], {"k": str(KEY)})
    DataEditorService._key_clause(table, ["k"], {"k": KEY})
    for value in ("x", None, 1):
        with pytest.raises(HTTPException) as error:
            DataEditorService._key_clause(table, ["k"], {"k": value})
        assert error.value.status_code == 400


def test_formulas_treat_uuid_and_time_as_text():
    assert evaluate_formula(f'[k] = "{KEY}"', {"k": KEY}) is True
    assert evaluate_formula('[t] >= "09:00"', {"t": time(9, 30)}) is True
    assert evaluate_formula('CONCAT([t], "/", [k])', {"t": time(9, 30), "k": KEY}) == f"09:30:00/{KEY}"


def test_time_column_can_be_saved_imported_and_reverted(client):
    with SessionLocal() as db:
        db.execute(text("DROP TABLE IF EXISTS t_shift"))
        db.execute(text("CREATE TABLE t_shift (id INTEGER PRIMARY KEY, start TIME, version INTEGER NOT NULL DEFAULT 1)"))
        db.execute(text("INSERT INTO t_shift(id, start) VALUES (1, '08:00:00.000000')"))
        table = ManagedTable(
            schema_name="public", physical_table_name="t_shift", logical_table_name="勤務", status="approved",
            is_active=True, version=1,
        )
        db.add(table)
        db.flush()
        for name, data_type in (("id", "bigint"), ("start", "time")):
            db.add(
                ManagedColumn(
                    table_id=table.id, physical_column_name=name, logical_column_name=name, data_type=data_type,
                    is_nullable=name != "id", is_primary_key=name == "id", is_active=True, version=1,
                )
            )
        db.commit()
        url = f"/api/data-editor/tables/{table.id}"
    try:
        headers, _ = login(client)
        saved = client.put(url + "/rows", headers=headers, json={"key": {"id": 1}, "version": 1, "values": {"start": "09:30"}})
        assert saved.status_code == 200, saved.text
        assert saved.json()["start"] == "09:30:00"
        invalid = client.put(url + "/rows", headers=headers, json={"key": {"id": 1}, "version": 2, "values": {"start": "x"}})
        assert invalid.status_code == 422
        with SessionLocal() as db:
            log = db.scalar(select(AuditLog).where(AuditLog.entity_type == "data:public.t_shift"))
            assert (log.before_data["start"], log.after_data["start"]) == ("08:00:00", "09:30:00")
            log_id = log.id
        reverted = client.post(f"/api/audit-logs/{log_id}/revert", headers=headers)
        assert reverted.status_code == 200, reverted.text
        assert client.get(url).json()["rows"][0]["start"] == "08:00:00"
        result = client.post(
            url + "/import?dry_run=false", headers=headers, files={"file": ("a.csv", "id,start,version\n1,10:15,3\n", "text/csv")}
        )
        assert result.json()["applied"], result.text
    finally:
        with SessionLocal() as db:
            db.execute(text("DROP TABLE t_shift"))
            db.commit()
