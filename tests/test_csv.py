from sqlalchemy import select

from app.database import SessionLocal
from app.models.audit_log import AuditLog
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from conftest import login


def test_table_and_column_csv(client):
    headers, _ = login(client)
    response = client.post(
        "/tables/import",
        headers=headers,
        files={
            "file": (
                "tables.csv",
                "schema_name,physical_table_name,logical_table_name,status,is_active\npublic,m_processes,工程マスタ,draft,true\n",
                "text/csv",
            )
        },
    )
    assert response.status_code == 200
    assert "showToast" in response.headers["hx-trigger"]
    export = client.get("/tables/export", headers=headers)
    assert export.status_code == 200
    assert "m_processes" in export.text
    with SessionLocal() as db:
        table = db.scalar(select(ManagedTable).where(ManagedTable.physical_table_name == "m_processes"))
        assert table is not None
        assert db.scalar(select(AuditLog).where(AuditLog.operation == "IMPORT")) is not None

    response = client.post(
        f"/tables/{table.id}/columns/import",
        headers=headers,
        files={
            "file": (
                "columns.csv",
                "physical_column_name,logical_column_name,data_type,is_active\nprocess_code,工程コード,varchar,true\n",
                "text/csv",
            )
        },
    )
    assert response.status_code == 200
    assert "showToast" in response.headers["hx-trigger"]
    assert "process_code" in client.get(f"/tables/{table.id}/columns/export", headers=headers).text
    with SessionLocal() as db:
        assert db.scalar(select(ManagedColumn).where(ManagedColumn.physical_column_name == "process_code")) is not None


def test_invalid_csv_does_not_update(client):
    headers, _ = login(client)
    response = client.post(
        "/tables/import",
        headers=headers,
        files={"file": ("tables.csv", "schema_name,physical_table_name,logical_table_name\n,broken,\n", "text/csv")},
    )
    assert response.status_code == 400
    with SessionLocal() as db:
        assert db.scalar(select(ManagedTable)) is None
