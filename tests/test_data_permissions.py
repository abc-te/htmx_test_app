from sqlalchemy import select

from app.database import SessionLocal
from app.models.audit_log import AuditLog
from app.models.data_permission import DataPermission
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.user import User
from conftest import login


def test_admin_can_save_user_table_and_column_permissions(client):
    headers, _ = login(client)
    with SessionLocal() as db:
        viewer = db.scalar(select(User).where(User.login_id == "viewer"))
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
            ManagedColumn(
                table_id=table.id, physical_column_name="product_type", logical_column_name="区分",
                data_type="varchar", is_nullable=True, is_active=True, version=1,
            ),
        ])
        db.commit()
        viewer_id, table_id = viewer.id, table.id

    page = client.get(f"/admin/permissions?user_id={viewer_id}")
    assert page.status_code == 200
    assert "実データ権限管理" in page.text
    assert "データ編集・CSV取込" in page.text
    assert "データ編集・CSV取込・無効化" not in page.text
    saved = client.post(
        f"/admin/permissions/{viewer_id}/{table_id}",
        headers=headers,
        data={
            "can_view": "true", "can_edit": "true",
            "visible_columns": ["name"], "editable_columns": ["name"],
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303
    with SessionLocal() as db:
        permission = db.scalar(select(DataPermission))
        assert permission.can_view is True
        assert permission.can_edit is True
        assert permission.visible_columns == ["id", "name"]
        assert permission.editable_columns == ["name"]
        assert db.scalar(select(AuditLog).where(AuditLog.entity_type == "data_permission"))


def test_non_admin_cannot_manage_permissions(client):
    login(client, "viewer")
    assert client.get("/admin/permissions").status_code == 403
