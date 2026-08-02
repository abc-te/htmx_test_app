from sqlalchemy import select

from app.database import SessionLocal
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
    with SessionLocal() as db:
        return db.scalar(select(ManagedTable).where(ManagedTable.physical_table_name == "m_products"))


def test_table_list_create_update_disable_and_lock(client):
    headers, _ = login(client)
    assert client.get("/tables").status_code == 200
    table = create_table(client, headers)
    assert table is not None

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

    disabled = client.delete(f"/tables/{table.id}", headers=headers, follow_redirects=False)
    assert disabled.status_code == 303
    with SessionLocal() as db:
        assert db.get(ManagedTable, table.id).is_active is False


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

