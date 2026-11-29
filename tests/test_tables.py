from sqlalchemy import select

from app.database import SessionLocal
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from conftest import login


def create_table(client, headers):
    response = client.post(
        "/tables",
        headers=headers,
        data={
            "schema_name": "public",
            "physical_table_name": "m_products",
            "logical_table_name": "製品マスタ",
            "status": "draft",
            "is_active": "on",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("?toast=table-created")
    with SessionLocal() as db:
        return db.scalar(select(ManagedTable).where(ManagedTable.physical_table_name == "m_products"))


def test_table_list_create_update_disable_and_lock(client):
    headers, _ = login(client)
    table_list = client.get("/tables")
    assert table_list.status_code == 200
    assert '>詳細</a>' not in table_list.text
    assert '/edit"' not in table_list.text
    assert "<th>操作</th>" not in table_list.text
    assert "管理対象のみ" in table_list.text
    assert "管理対象外のみ" in table_list.text
    assert 'value="review"' not in table_list.text
    table = create_table(client, headers)
    assert table is not None
    assert f'/tables/{table.id}/edit"' not in client.get("/tables").text

    edit_form = client.get(f"/tables/{table.id}/edit")
    assert edit_form.status_code == 200
    assert "識別情報" in edit_form.text
    assert "概要・利用目的" in edit_form.text
    assert "管理・運用情報" in edit_form.text
    assert "関連情報・備考" in edit_form.text
    assert "確定</option>" in edit_form.text

    edit = client.put(
        f"/tables/{table.id}",
        headers=headers,
        data={
            "schema_name": "public",
            "physical_table_name": "m_products",
            "logical_table_name": "製品管理マスタ",
            "status": "approved",
            "is_active": "on",
            "version": table.version,
        },
        follow_redirects=False,
    )
    assert edit.status_code == 303
    assert edit.headers["location"].endswith("?toast=table-updated")

    detail = client.get(f"/tables/{table.id}")
    assert 'id="column-filter"' in detail.text
    assert 'id="column-table" class="column-table-scroll"' in detail.text
    assert "提供元システム" in detail.text
    assert "発生源" not in detail.text
    assert "管理対象から外す" in detail.text
    assert "物理テーブルと実データは削除されません" in detail.text
    assert "その他の操作" in detail.text
    assert "← テーブル一覧" in detail.text

    stale = client.put(
        f"/tables/{table.id}",
        headers=headers,
        data={
            "schema_name": "public",
            "physical_table_name": "m_products",
            "logical_table_name": "古い更新",
            "status": "approved",
            "version": 0,
        },
    )
    assert "他のユーザーによって更新されています" in stale.text

    disabled = client.delete(f"/tables/{table.id}?version={table.version + 1}", headers=headers, follow_redirects=False)
    assert disabled.status_code == 303
    assert disabled.headers["location"] == "/tables?toast=table-disabled"
    with SessionLocal() as db:
        assert db.get(ManagedTable, table.id).is_active is False
    inactive_detail = client.get(f"/tables/{table.id}")
    assert "管理対象外" in inactive_detail.text
    assert "管理対象から外す" not in inactive_detail.text


def test_table_duplicate_and_required_validation(client):
    headers, _ = login(client)
    create_table(client, headers)
    duplicate = client.post(
        "/tables",
        headers=headers,
        data={
            "schema_name": "public",
            "physical_table_name": "m_products",
            "logical_table_name": "重複",
            "status": "draft",
        },
    )
    assert "既に使用されています" in duplicate.text
    required = client.post("/tables", headers=headers, data={"status": "draft"})
    assert "必須項目です" in required.text
    invalid_status = client.post(
        "/tables",
        headers=headers,
        data={
            "schema_name": "public",
            "physical_table_name": "m_invalid_status",
            "logical_table_name": "不正ステータス",
            "status": "active",
        },
    )
    assert "状態が正しくありません" in invalid_status.text


def test_htmx_table_create_redirects_to_success_toast(client):
    headers, _ = login(client)
    response = client.post(
        "/tables",
        headers=headers | {"HX-Request": "true"},
        data={
            "schema_name": "public",
            "physical_table_name": "m_htmx_test",
            "logical_table_name": "HTMXテスト",
            "status": "draft",
            "is_active": "on",
        },
    )
    assert response.status_code == 204
    assert response.headers["hx-redirect"].endswith("?toast=table-created")


def test_viewer_table_list_does_not_show_empty_actions_column(client):
    login(client, "viewer")
    response = client.get("/tables")
    assert response.status_code == 200
    assert "<th>操作</th>" not in response.text


def test_table_detail_shows_outgoing_incoming_and_unresolved_relations(client):
    login(client)
    with SessionLocal() as db:
        departments = ManagedTable(
            schema_name="public",
            physical_table_name="m_departments",
            logical_table_name="部署マスタ",
            status="approved",
            is_active=True,
        )
        employees = ManagedTable(
            schema_name="public",
            physical_table_name="m_employees",
            logical_table_name="社員マスタ",
            status="approved",
            is_active=True,
        )
        db.add_all([departments, employees])
        db.flush()
        db.add_all(
            [
                ManagedColumn(
                    table_id=employees.id,
                    physical_column_name="department_code",
                    logical_column_name="部署コード",
                    data_type="varchar",
                    is_foreign_key=True,
                    foreign_table_name="m_departments",
                    foreign_column_name="code",
                    is_active=True,
                ),
                ManagedColumn(
                    table_id=employees.id,
                    physical_column_name="external_code",
                    logical_column_name="外部コード",
                    data_type="varchar",
                    is_foreign_key=True,
                    foreign_table_name="external_master",
                    foreign_column_name="code",
                    is_active=True,
                ),
            ]
        )
        db.commit()
        department_id = departments.id
        employee_id = employees.id

    employee_detail = client.get(f"/tables/{employee_id}")
    assert employee_detail.status_code == 200
    assert "関連テーブル" in employee_detail.text
    assert "参照先" in employee_detail.text
    assert f'href="/tables/{department_id}"' in employee_detail.text
    assert "部署マスタ" in employee_detail.text
    assert "department_code" in employee_detail.text
    assert "external_master" in employee_detail.text
    assert "定義未登録" in employee_detail.text

    department_detail = client.get(f"/tables/{department_id}")
    assert department_detail.status_code == 200
    assert "参照元" in department_detail.text
    assert f'href="/tables/{employee_id}"' in department_detail.text
    assert "社員マスタ" in department_detail.text
