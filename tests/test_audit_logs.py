from sqlalchemy import select

from app.database import SessionLocal
from app.models.audit_log import AuditLog
from app.models.user import User
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.masters.product import Product
from conftest import login


def test_admin_can_filter_and_view_field_level_audit_history(client):
    headers, _ = login(client)
    with SessionLocal() as db:
        admin = db.query(User).filter(User.login_id == "admin").one()
        db.add(
            AuditLog(
                entity_type="data:public.m_products",
                entity_id=10,
                operation="UPDATE",
                before_data={"code": "P-010", "name": "変更前", "password_hash": "old"},
                after_data={"code": "P-010", "name": "変更後", "password_hash": "new"},
                changed_by=admin.id,
            )
        )
        db.commit()

    bootstrap = client.get("/api/audit-logs/bootstrap")
    assert bootstrap.status_code == 200
    response = client.get("/api/audit-logs?scope=data&operation=UPDATE&keyword=Admin")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["user"]["login_id"] == "admin"
    changes = {change["field"]: change for change in body["items"][0]["changes"]}
    assert changes["name"]["before"] == "変更前"
    assert changes["name"]["after"] == "変更後"
    assert changes["password_hash"]["before"] == "••••••••"
    assert changes["password_hash"]["after"] == "••••••••"


def test_readonly_cannot_view_audit_history(client):
    login(client, "viewer")
    assert client.get("/api/audit-logs").status_code == 403
    assert client.get("/audit-logs").status_code == 403


def test_admin_can_revert_latest_data_change(client):
    headers, _ = login(client)
    with SessionLocal() as db:
        table = ManagedTable(
            schema_name="public", physical_table_name="m_products",
            logical_table_name="製品", status="approved", is_active=True, version=1,
        )
        db.add(table)
        db.flush()
        db.add_all([
            ManagedColumn(
                table_id=table.id, physical_column_name="id", logical_column_name="ID",
                data_type="bigint", is_primary_key=True, is_nullable=False, is_active=True, version=1,
            ),
            ManagedColumn(
                table_id=table.id, physical_column_name="name", logical_column_name="製品名",
                data_type="varchar", is_nullable=False, is_active=True, version=1,
            ),
        ])
        product = Product(code="P-UNDO", name="変更前", is_active=True, version=1)
        db.add(product)
        db.flush()
        db.commit()
        product_id = product.id

    updated = client.put(
        f"/api/data-editor/tables/{table.id}/rows",
        headers=headers,
        json={"key": {"id": product_id}, "version": 1, "values": {"name": "変更後"}},
    )
    assert updated.status_code == 200
    with SessionLocal() as db:
        audit_id = db.scalar(select(AuditLog.id).where(AuditLog.operation == "UPDATE"))

    reverted = client.post(f"/api/audit-logs/{audit_id}/revert", headers=headers)
    assert reverted.status_code == 200
    with SessionLocal() as db:
        product = db.get(Product, product_id)
        assert product.name == "変更前"
        assert product.version == 3
        revert_log = db.scalar(select(AuditLog).where(AuditLog.operation == "REVERT"))
        assert revert_log.request_id == f"revert:{audit_id}"

    repeated = client.post(f"/api/audit-logs/{audit_id}/revert", headers=headers)
    assert repeated.status_code == 409
