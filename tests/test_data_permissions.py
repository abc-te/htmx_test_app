import pytest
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
    assert "編集できる" in page.text and "見せない" in page.text
    saved = save(client, headers, viewer_id, page.text, {table_id: ("edit", ["name"], ["name"])})
    assert saved.status_code == 200
    assert "showToast" in saved.headers["hx-trigger"]
    permission = get_permission(table_id)
    assert permission.can_view is True
    assert permission.can_edit is True
    assert permission.visible_columns == ["id", "name"]
    assert permission.editable_columns == ["name"]
    with SessionLocal() as db:
        assert db.scalar(select(AuditLog).where(AuditLog.entity_type == "data_permission"))
    logs = client.get("/api/audit-logs?entity_type=data_permission").json()
    assert logs["items"][0]["entity_label"] == "実データ権限"

    page = client.get(f"/admin/permissions?user_id={viewer_id}").text
    unchanged = save(client, headers, viewer_id, page, {table_id: ("edit", ["name"], ["name"])})
    assert unchanged.status_code == 200
    with SessionLocal() as db:
        assert len(db.scalars(select(AuditLog).where(AuditLog.entity_type == "data_permission")).all()) == 1

    hidden = save(client, headers, viewer_id, page, {table_id: ("none", ["name"], ["name"])})
    assert hidden.status_code == 200
    permission = get_permission(table_id)
    assert (permission.can_view, permission.can_edit) == (False, False)
    assert permission.visible_columns == [] and permission.editable_columns == []


def save(client, headers, user_id, page, states):
    data = {"table_id": [str(table_id) for table_id in states]}
    for table_id, (level, visible, editable) in states.items():
        data[f"original_{table_id}"] = page.split(f'name="original_{table_id}" value="')[1].split('"')[0]
        data[f"level_{table_id}"] = level
        data[f"visible_{table_id}"] = visible
        data[f"editable_{table_id}"] = editable
    return client.post(
        f"/admin/permissions/{user_id}", headers=headers | {"HX-Request": "true"}, data=data
    )


def get_permission(table_id):
    with SessionLocal() as db:
        return db.scalar(select(DataPermission).where(DataPermission.table_id == table_id))


@pytest.fixture
def two_tables(client):
    with SessionLocal() as db:
        tables = []
        for name in ("m_products", "m_suppliers"):
            table = ManagedTable(
                schema_name="public", physical_table_name=name, logical_table_name=name,
                status="approved", is_active=True, version=1,
            )
            db.add(table)
            db.flush()
            db.add_all([
                ManagedColumn(
                    table_id=table.id, physical_column_name=column, logical_column_name=column,
                    data_type="varchar", is_primary_key=column == "id", is_active=True, version=1,
                )
                for column in ("id", "code", "name")
            ])
            tables.append(table.id)
        viewer_id = db.scalar(select(User.id).where(User.login_id == "viewer"))
        db.commit()
        return viewer_id, *tables


def test_multiple_tables_are_saved_together_and_errors_save_nothing(client, two_tables):
    headers, _ = login(client)
    viewer_id, first, second = two_tables
    page = client.get(f"/admin/permissions?user_id={viewer_id}").text
    failed = save(client, headers, viewer_id, page, {
        first: ("view", ["code", "name"], []), second: ("edit", ["code"], []),
    })
    assert failed.status_code == 400
    assert "編集できる列を1つ以上選ぶか" in failed.text
    assert get_permission(first) is None and get_permission(second) is None

    invalid = save(client, headers, viewer_id, page, {second: ("edit", ["code"], ["name"])})
    assert "見せる列の中から" in invalid.text
    assert save(client, headers, viewer_id, page, {second: ("owner", ["code"], [])}).status_code == 400

    saved = save(client, headers, viewer_id, page, {
        first: ("view", ["code", "name"], []), second: ("edit", ["code"], ["code", "id", "unknown"]),
    })
    assert saved.status_code == 200
    assert get_permission(first).can_edit is False
    assert get_permission(second).editable_columns == ["code"]


def test_permission_conflict_is_detected_and_untouched_tables_are_kept(client, two_tables):
    headers, _ = login(client)
    viewer_id, first, second = two_tables
    stale = client.get(f"/admin/permissions?user_id={viewer_id}").text
    save(client, headers, viewer_id, stale, {first: ("view", ["code"], [])})

    # 古い画面で別のテーブルだけを変更しても、先の変更は消えない。
    kept = save(client, headers, viewer_id, stale, {first: ("none", [], []), second: ("view", ["code"], [])})
    assert kept.status_code == 200
    assert get_permission(first).can_view is True

    for _ in range(2):
        conflict = save(client, headers, viewer_id, stale, {first: ("edit", ["code"], ["code"])})
        assert conflict.status_code == 400
        assert "他の管理者が変更しました" in conflict.text
    assert get_permission(first).can_edit is False


def test_all_columns_setting_is_kept_while_all_columns_are_selected(client, two_tables):
    headers, _ = login(client)
    viewer_id, first, _ = two_tables
    with SessionLocal() as db:
        db.add(DataPermission(
            user_id=viewer_id, table_id=first, can_view=True, can_edit=False,
            visible_columns=[], editable_columns=[],
        ))
        db.commit()
    page = client.get(f"/admin/permissions?user_id={viewer_id}").text
    save(client, headers, viewer_id, page, {first: ("edit", ["code", "name"], ["name"])})
    assert get_permission(first).visible_columns == []
    page = client.get(f"/admin/permissions?user_id={viewer_id}").text
    save(client, headers, viewer_id, page, {first: ("edit", ["name"], ["name"])})
    assert get_permission(first).visible_columns == ["id", "name"]


def test_table_list_links_to_data_only_when_allowed(client, two_tables):
    viewer_id, first, second = two_tables
    with SessionLocal() as db:
        db.add(DataPermission(
            user_id=viewer_id, table_id=first, can_view=True, can_edit=False,
            visible_columns=[], editable_columns=[],
        ))
        db.commit()
    login(client)
    admin_page = client.get("/tables").text
    assert f"/data-editor?table={first}" in admin_page and f"/data-editor?table={second}" in admin_page
    login(client, "viewer")
    viewer_page = client.get("/tables").text
    assert f"/data-editor?table={first}" in viewer_page
    assert f"/data-editor?table={second}" not in viewer_page
    assert "データを開く" in client.get(f"/tables/{first}").text
    assert "データを開く" not in client.get(f"/tables/{second}").text


def test_non_admin_cannot_manage_permissions(client, two_tables):
    viewer_id, first, _ = two_tables
    headers, _ = login(client, "viewer")
    assert client.get("/admin/permissions").status_code == 403
    response = client.post(
        f"/admin/permissions/{viewer_id}", headers=headers,
        data={"table_id": first, f"level_{first}": "view", f"visible_{first}": "code"},
    )
    assert response.status_code == 403
    assert get_permission(first) is None
