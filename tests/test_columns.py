from sqlalchemy import select

from app.database import SessionLocal
from app.models.managed_column import ManagedColumn
from conftest import login
from test_tables import create_table


def create_column(client, headers, table_id):
    response = client.post(
        f"/tables/{table_id}/columns",
        headers=headers,
        data={
            "physical_column_name": "product_code",
            "logical_column_name": "製品コード",
            "data_type": "varchar",
            "is_nullable": "",
            "is_active": "on",
        },
    )
    assert response.status_code == 200
    assert "showToast" in response.headers["hx-trigger"]
    assert "HX-Retarget".lower() in response.headers
    assert "値の候補" in response.text
    assert "代表値" not in response.text
    with SessionLocal() as db:
        return db.scalar(select(ManagedColumn).where(ManagedColumn.physical_column_name == "product_code"))


def test_column_crud_duplicate_required_and_lock(client):
    headers, _ = login(client)
    table = create_table(client, headers)
    assert client.get(f"/tables/{table.id}/columns").status_code == 200
    column = create_column(client, headers, table.id)

    update = client.put(
        f"/tables/{table.id}/columns/{column.id}",
        headers=headers,
        data={
            "physical_column_name": "product_code",
            "logical_column_name": "製品コード改",
            "data_type": "varchar",
            "is_active": "on",
            "version": column.version,
        },
    )
    assert update.status_code == 200
    assert "showToast" in update.headers["hx-trigger"]

    stale = client.put(
        f"/tables/{table.id}/columns/{column.id}",
        headers=headers,
        data={"physical_column_name": "product_code", "logical_column_name": "古い", "data_type": "varchar", "version": 0},
    )
    assert "他のユーザーによって更新されています" in stale.text

    duplicate = client.post(
        f"/tables/{table.id}/columns",
        headers=headers,
        data={"physical_column_name": "product_code", "logical_column_name": "重複", "data_type": "varchar"},
    )
    assert "既に使用されています" in duplicate.text
    required = client.post(f"/tables/{table.id}/columns", headers=headers, data={})
    assert "必須項目です" in required.text
    disabled = client.delete(f"/tables/{table.id}/columns/{column.id}", headers=headers)
    assert disabled.status_code == 200
    assert "showToast" in disabled.headers["hx-trigger"]
