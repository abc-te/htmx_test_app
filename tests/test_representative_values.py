from sqlalchemy import select

from app.database import SessionLocal
from app.models.representative_value import RepresentativeValue
from conftest import login
from test_columns import create_column
from test_tables import create_table


def create_value(client, headers, column_id):
    response = client.post(
        f"/columns/{column_id}/representative-values",
        headers=headers,
        data={"value": "A", "label": "完成品", "is_active": "on"},
    )
    assert response.status_code == 200
    assert "showToast" in response.headers["hx-trigger"]
    with SessionLocal() as db:
        return db.scalar(select(RepresentativeValue).where(RepresentativeValue.value == "A"))


def test_representative_value_crud_duplicate_required_and_lock(client):
    headers, _ = login(client)
    table = create_table(client, headers)
    column = create_column(client, headers, table.id)
    assert client.get(f"/columns/{column.id}/representative-values").status_code == 200
    value = create_value(client, headers, column.id)

    update = client.put(
        f"/columns/{column.id}/representative-values/{value.id}",
        headers=headers,
        data={"value": "A", "label": "完成品改", "version": value.version, "is_active": "on"},
    )
    assert update.status_code == 200
    assert "showToast" in update.headers["hx-trigger"]
    stale = client.put(
        f"/columns/{column.id}/representative-values/{value.id}",
        headers=headers,
        data={"value": "A", "label": "古い", "version": 0},
    )
    assert "他のユーザーによって更新されています" in stale.text
    duplicate = client.post(
        f"/columns/{column.id}/representative-values",
        headers=headers,
        data={"value": "A", "label": "重複"},
    )
    assert "既に候補として登録されています" in duplicate.text
    required = client.post(f"/columns/{column.id}/representative-values", headers=headers, data={})
    assert "必須項目です" in required.text
    disabled = client.delete(f"/columns/{column.id}/representative-values/{value.id}?version={value.version + 1}", headers=headers)
    assert disabled.status_code == 200
    assert "showToast" in disabled.headers["hx-trigger"]
