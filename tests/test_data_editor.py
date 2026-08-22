import json

from sqlalchemy import select

from app.database import SessionLocal
from app.models.audit_log import AuditLog
from app.models.data_permission import DataPermission
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.masters.department import Department
from app.models.masters.equipment import Equipment
from app.models.masters.product import Product
from app.models.masters.supplier import Supplier
from app.models.user import User
from conftest import login


def prepare_product_metadata():
    with SessionLocal() as db:
        table = ManagedTable(
            schema_name="public",
            physical_table_name="m_products",
            logical_table_name="製品マスタ",
            status="approved",
            is_active=True,
            version=1,
        )
        db.add(table)
        db.flush()
        db.add_all(
            [
                ManagedColumn(
                    table_id=table.id,
                    physical_column_name=name,
                    logical_column_name=label,
                    data_type=data_type,
                    value_range="A/B/C" if name == "product_type" else None,
                    is_nullable=nullable,
                    is_primary_key=name == "id",
                    sort_order=index * 10,
                    is_active=True,
                    version=1,
                )
                for index, (name, label, data_type, nullable) in enumerate(
                    [
                        ("id", "ID", "bigint", False),
                        ("code", "製品コード", "varchar", False),
                        ("name", "製品名", "varchar", False),
                        ("product_type", "製品区分", "varchar", True),
                        ("is_active", "有効", "boolean", False),
                    ],
                    1,
                )
            ]
        )
        db.add(
            ManagedColumn(
                table_id=table.id,
                physical_column_name="display_label",
                logical_column_name="表示名（計算）",
                data_type="varchar",
                column_kind="calculated",
                calculation_formula='CONCAT([code], " / ", [name])',
                is_nullable=True,
                sort_order=35,
                is_active=True,
                version=1,
            )
        )
        db.commit()
        return table.id


def test_data_editor_create_update_disable_and_audit(client):
    table_id = prepare_product_metadata()
    headers, _ = login(client)

    bootstrap = client.get("/api/data-editor/bootstrap")
    assert bootstrap.status_code == 200
    assert bootstrap.json()["tables"][0]["available"] is True

    created = client.post(
        f"/api/data-editor/tables/{table_id}/rows",
        headers=headers,
        json={
            "values": {
                "code": "P-001",
                "name": "テスト製品",
                "product_type": "A",
                "is_active": True,
            }
        },
    )
    assert created.status_code == 200
    row = created.json()
    assert row["version"] == 1
    assert row["display_label"] == "P-001 / テスト製品"

    listed = client.get(f"/api/data-editor/tables/{table_id}?keyword=P-001").json()
    assert listed["total"] == 1
    assert listed["columns"][0]["editable"] is False

    updated = client.put(
        f"/api/data-editor/tables/{table_id}/rows",
        headers=headers,
        json={
            "key": {"id": row["id"]},
            "version": row["version"],
            "values": {"name": "更新製品"},
        },
    )
    assert updated.status_code == 200
    assert updated.json()["version"] == 2
    assert updated.json()["display_label"] == "P-001 / 更新製品"

    stale = client.put(
        f"/api/data-editor/tables/{table_id}/rows",
        headers=headers,
        json={"key": {"id": row["id"]}, "version": 1, "values": {"name": "競合"}},
    )
    assert stale.status_code == 409

    disabled = client.request(
        "DELETE",
        f"/api/data-editor/tables/{table_id}/rows",
        headers=headers,
        json={"key": {"id": row["id"]}, "version": 2},
    )
    assert disabled.status_code == 200
    inactive = client.get(f"/api/data-editor/tables/{table_id}?active=inactive").json()
    assert inactive["total"] == 1
    assert inactive["rows"][0]["is_active"] is False

    restored = client.post(
        f"/api/data-editor/tables/{table_id}/rows/restore",
        headers=headers,
        json={"key": {"id": row["id"]}, "version": 3},
    )
    assert restored.status_code == 200
    assert restored.json()["is_active"] is True
    assert client.get(f"/api/data-editor/tables/{table_id}?active=inactive").json()["total"] == 0
    with SessionLocal() as db:
        product = db.get(Product, row["id"])
        assert product.is_active is True
        logs = db.scalars(
            select(AuditLog).where(AuditLog.entity_type == "data:public.m_products")
        ).all()
        assert len(logs) == 4
        assert logs[-1].operation == "RESTORE"


def test_data_editor_column_filters_apply_to_list_and_export(client):
    table_id = prepare_product_metadata()
    login(client)
    with SessionLocal() as db:
        db.add_all(
            [
                Product(code="P-FILTER-A", name="列フィルター対象", product_type="A", is_active=True, version=1),
                Product(code="P-FILTER-B", name="列フィルター対象", product_type="B", is_active=False, version=1),
                Product(code="P-OTHER", name="別の製品", product_type="A", is_active=True, version=1),
            ]
        )
        db.commit()

    filters = json.dumps(
        [
            {"column": "name", "operator": "contains", "value": "フィルター対象"},
            {"column": "product_type", "operator": "equals", "value": "A"},
        ]
    )
    listed = client.get(
        f"/api/data-editor/tables/{table_id}",
        params={"active": "all", "filters": filters},
    )
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["rows"][0]["code"] == "P-FILTER-A"
    assert len(listed.json()["filters"]) == 2

    compact = client.get(
        f"/api/data-editor/tables/{table_id}",
        params={
            "page_size": 2,
            "active": "all",
            "filters": filters,
            "include_metadata": "false",
            "include_total": "false",
        },
    )
    assert compact.status_code == 200
    assert len(compact.json()["rows"]) == 1
    assert "columns" not in compact.json()
    assert "table" not in compact.json()
    assert "total" not in compact.json()

    inactive_filter = json.dumps(
        [{"column": "is_active", "operator": "equals", "value": "false"}]
    )
    inactive = client.get(
        f"/api/data-editor/tables/{table_id}",
        params={"active": "all", "filters": inactive_filter},
    ).json()
    assert [row["code"] for row in inactive["rows"]] == ["P-FILTER-B"]

    exported = client.get(
        f"/api/data-editor/tables/{table_id}/export",
        params={"active": "all", "filters": filters},
    )
    assert exported.status_code == 200
    assert "P-FILTER-A" in exported.text
    assert "P-FILTER-B" not in exported.text

    invalid = client.get(
        f"/api/data-editor/tables/{table_id}",
        params={"filters": json.dumps([{"column": "unknown", "operator": "equals", "value": "x"}])},
    )
    assert invalid.status_code == 400


def test_data_editor_csv_preview_export_and_atomic_import(client):
    table_id = prepare_product_metadata()
    headers, _ = login(client)
    created = client.post(
        f"/api/data-editor/tables/{table_id}/rows",
        headers=headers,
        json={
            "values": {
                "code": "P-CSV-1",
                "name": "CSV更新前",
                "product_type": "A",
                "is_active": True,
            }
        },
    ).json()

    exported = client.get(f"/api/data-editor/tables/{table_id}/export")
    assert exported.status_code == 200
    assert "display_label" in exported.text
    csv_content = (
        "id,code,name,product_type,is_active,display_label,version\n"
        f'{created["id"]},P-CSV-1,CSV更新後,B,true,,{created["version"]}\n'
        ",P-CSV-2,CSV新規,A,true,,\n"
    )
    preview = client.post(
        f"/api/data-editor/tables/{table_id}/import?dry_run=true",
        headers=headers,
        files={"file": ("products.csv", csv_content, "text/csv")},
    )
    assert preview.status_code == 200
    assert preview.json()["errors"] == []
    assert preview.json()["insert_count"] == 1
    assert preview.json()["update_count"] == 1

    applied = client.post(
        f"/api/data-editor/tables/{table_id}/import?dry_run=false",
        headers=headers,
        files={"file": ("products.csv", csv_content, "text/csv")},
    )
    assert applied.status_code == 200
    assert applied.json()["applied"] is True
    with SessionLocal() as db:
        assert db.scalar(select(Product).where(Product.code == "P-CSV-1")).name == "CSV更新後"
        assert db.scalar(select(Product).where(Product.code == "P-CSV-2")).name == "CSV新規"

    invalid_csv = "id,code,name,product_type,is_active,version\n,P-CSV-3,不正,X,true,\n"
    invalid = client.post(
        f"/api/data-editor/tables/{table_id}/import?dry_run=true",
        headers=headers,
        files={"file": ("invalid.csv", invalid_csv, "text/csv")},
    )
    assert invalid.status_code == 200
    assert invalid.json()["errors"][0]["fields"]["product_type"]

    conflict_csv = (
        "id,code,name,product_type,is_active,version\n"
        f'{created["id"]},P-CSV-1,取り消される更新,B,true,2\n'
        ",P-CSV-2,重複行,A,true,\n"
    )
    conflict = client.post(
        f"/api/data-editor/tables/{table_id}/import?dry_run=false",
        headers=headers,
        files={"file": ("conflict.csv", conflict_csv, "text/csv")},
    )
    assert conflict.status_code == 200
    assert conflict.json()["applied"] is False
    assert conflict.json()["errors"]
    with SessionLocal() as db:
        assert db.scalar(select(Product).where(Product.code == "P-CSV-1")).name == "CSV更新後"


def test_readonly_cannot_edit_data(client):
    table_id = prepare_product_metadata()
    with SessionLocal() as db:
        viewer = db.scalar(select(User).where(User.login_id == "viewer"))
        db.add(
            DataPermission(
                user_id=viewer.id, table_id=table_id, can_view=True, can_edit=False,
                visible_columns=[], editable_columns=[],
            )
        )
        db.commit()
    headers, _ = login(client, "viewer")
    assert client.get(f"/api/data-editor/tables/{table_id}").status_code == 200
    response = client.post(
        f"/api/data-editor/tables/{table_id}/rows",
        headers=headers,
        json={"values": {"code": "P-002", "name": "不可", "is_active": True}},
    )
    assert response.status_code == 403
    assert response.headers["content-type"].startswith("application/json")


def test_table_and_column_permissions_are_enforced(client):
    table_id = prepare_product_metadata()
    with SessionLocal() as db:
        viewer = db.scalar(select(User).where(User.login_id == "viewer"))
        db.add(
            Product(
                code="P-PERM", name="権限変更前", product_type="A",
                is_active=True, version=1,
            )
        )
        db.add(
            DataPermission(
                user_id=viewer.id,
                table_id=table_id,
                can_view=True,
                can_edit=True,
                visible_columns=["id", "code", "name"],
                editable_columns=["name"],
            )
        )
        db.commit()

    headers, _ = login(client, "viewer")
    bootstrap = client.get("/api/data-editor/bootstrap").json()
    assert [item["id"] for item in bootstrap["tables"]] == [table_id]
    assert bootstrap["tables"][0]["can_edit"] is True
    dataset = client.get(f"/api/data-editor/tables/{table_id}").json()
    assert [column["name"] for column in dataset["columns"]] == ["id", "code", "name"]
    assert next(column for column in dataset["columns"] if column["name"] == "name")["editable"] is True
    assert "product_type" not in dataset["rows"][0]
    row = dataset["rows"][0]

    allowed = client.put(
        f"/api/data-editor/tables/{table_id}/rows",
        headers=headers,
        json={"key": {"id": row["id"]}, "version": row["version"], "values": {"name": "権限変更後"}},
    )
    assert allowed.status_code == 200
    denied = client.put(
        f"/api/data-editor/tables/{table_id}/rows",
        headers=headers,
        json={"key": {"id": row["id"]}, "version": 2, "values": {"code": "P-DENIED"}},
    )
    assert denied.status_code == 400
    assert "編集できない列" in denied.json()["detail"]
    exported = client.get(f"/api/data-editor/tables/{table_id}/export")
    assert "product_type" not in exported.text.splitlines()[0]


def test_foreign_key_options_and_metadata_input_validation(client):
    with SessionLocal() as db:
        department_table = ManagedTable(
            schema_name="public", physical_table_name="m_departments",
            logical_table_name="部署", status="approved", is_active=True, version=1,
        )
        equipment_table = ManagedTable(
            schema_name="public", physical_table_name="m_equipments",
            logical_table_name="設備", status="approved", is_active=True, version=1,
        )
        supplier_table = ManagedTable(
            schema_name="public", physical_table_name="m_suppliers",
            logical_table_name="取引先", status="approved", is_active=True, version=1,
        )
        db.add_all([department_table, equipment_table, supplier_table])
        db.flush()

        def column(table_id, name, label, data_type="varchar", **kwargs):
            return ManagedColumn(
                table_id=table_id, physical_column_name=name, logical_column_name=label,
                data_type=data_type, is_nullable=kwargs.pop("is_nullable", True),
                is_active=True, version=1, **kwargs,
            )

        db.add_all(
            [
                column(department_table.id, "code", "部署コード", is_nullable=False),
                column(department_table.id, "name", "部署名", is_nullable=False),
                column(equipment_table.id, "id", "ID", "bigint", is_primary_key=True, is_nullable=False),
                column(equipment_table.id, "code", "設備コード", is_nullable=False),
                column(equipment_table.id, "name", "設備名", is_nullable=False),
                column(
                    equipment_table.id, "department_code", "管理部署", is_foreign_key=True,
                    foreign_table_name="m_departments", foreign_column_name="code",
                ),
                column(supplier_table.id, "id", "ID", "bigint", is_primary_key=True, is_nullable=False),
                column(supplier_table.id, "contact_email", "連絡先メール", input_format="email"),
            ]
        )
        db.add(
            Department(
                code="DEP-T01", name="テスト部署", department_level=1,
                is_active=True, version=1,
            )
        )
        db.add(
            Equipment(
                code="EQP-T01", name="テスト設備", department_code="DEP-T01",
                is_active=True, version=1,
            )
        )
        db.add(
            Supplier(
                code="SUP-T01", name="テスト取引先", supplier_type="MATERIAL",
                contact_email="valid@example.com", is_active=True, version=1,
            )
        )
        db.commit()
        equipment_id = equipment_table.id
        supplier_id = supplier_table.id

    headers, _ = login(client)
    equipment_data = client.get(f"/api/data-editor/tables/{equipment_id}").json()
    fk_column = next(item for item in equipment_data["columns"] if item["name"] == "department_code")
    assert {item["value"] for item in fk_column["options"]} == {"DEP-T01"}
    equipment_row = equipment_data["rows"][0]
    invalid_fk = client.put(
        f"/api/data-editor/tables/{equipment_id}/rows",
        headers=headers,
        json={
            "key": {"id": equipment_row["id"]}, "version": 1,
            "values": {"department_code": "DEP-NOT-FOUND"},
        },
    )
    assert invalid_fk.status_code == 422
    assert invalid_fk.json()["detail"]["fields"]["department_code"]

    supplier_data = client.get(f"/api/data-editor/tables/{supplier_id}").json()
    supplier_row = supplier_data["rows"][0]
    invalid_email = client.put(
        f"/api/data-editor/tables/{supplier_id}/rows",
        headers=headers,
        json={
            "key": {"id": supplier_row["id"]}, "version": 1,
            "values": {"contact_email": "not-an-email"},
        },
    )
    assert invalid_email.status_code == 422
    assert invalid_email.json()["detail"]["fields"]["contact_email"]
