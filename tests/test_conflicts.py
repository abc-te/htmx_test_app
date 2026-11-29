import json

from sqlalchemy import select, update

from app.database import SessionLocal
from app.models.change_proposal import ChangeProposal
from app.models.data_permission import DataPermission
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.masters.product import Product
from app.models.user import User
from conftest import login
from test_columns import create_column
from test_data_editor import prepare_product_metadata
from test_representative_values import create_value
from test_tables import create_table


def add_product(**values):
    with SessionLocal() as db:
        row = Product(code="P-1", name="元の名称", product_type="A", is_active=True, version=1, **values)
        db.add(row)
        db.commit()
        return row.id


def put(client, headers, table_id, row_id, version, values):
    return client.put(
        f"/api/data-editor/tables/{table_id}/rows", headers=headers,
        json={"key": {"id": row_id}, "version": version, "values": values},
    )


def test_conflict_returns_latest_row_and_merged_save_keeps_both_changes(client):
    table_id = prepare_product_metadata()
    row_id = add_product()
    headers, _ = login(client)
    assert put(client, headers, table_id, row_id, 1, {"product_type": "B"}).status_code == 200

    conflict = put(client, headers, table_id, row_id, 1, {"name": "自分の名称"})
    assert conflict.status_code == 409
    current = conflict.json()["detail"]["current"]
    assert (current["name"], current["product_type"], current["version"]) == ("元の名称", "B", 2)
    assert current["display_label"] == "P-1 / 元の名称"

    merged = put(client, headers, table_id, row_id, current["version"], {"name": "自分の名称"})
    assert merged.status_code == 200
    assert (merged.json()["name"], merged.json()["product_type"]) == ("自分の名称", "B")


def test_conflict_does_not_expose_hidden_columns(client):
    table_id = prepare_product_metadata()
    row_id = add_product()
    with SessionLocal() as db:
        viewer = db.scalar(select(User).where(User.login_id == "viewer"))
        db.add(
            DataPermission(
                user_id=viewer.id, table_id=table_id, can_view=True, can_edit=True,
                visible_columns=["id", "name"], editable_columns=["name"],
            )
        )
        db.commit()
    headers, _ = login(client, "viewer")
    conflict = put(client, headers, table_id, row_id, 0, {"name": "X"})
    assert conflict.status_code == 409
    assert set(conflict.json()["detail"]["current"]) == {"id", "name", "version"}


def test_stale_change_proposal_cannot_be_saved_by_resubmitting(client):
    headers, _ = login(client)
    table = create_table(client, headers)
    data = {"table": {"schema_name": "public", "physical_table_name": "m_products"}, "columns": []}

    def form(title, version):
        return {"title": title, "description": "説明", "proposal_json": json.dumps(data), "version": version}

    client.post(f"/tables/{table.id}/change-proposals", headers=headers, data=form("元", 1))
    with SessionLocal() as db:
        proposal_id = db.scalar(select(ChangeProposal.id))
    url = f"/change-proposals/{proposal_id}"
    saved = client.put(url, headers=headers | {"HX-Request": "true"}, data=form("先の変更", 1))
    assert saved.status_code == 204
    assert saved.headers["hx-redirect"] == url

    for _ in range(2):
        stale = client.put(url, headers=headers, data=form("後の変更", 1))
        assert stale.status_code == 400
        assert "他のユーザーによって更新されています" in stale.text
        assert 'name="version" value="1"' in stale.text
        assert 'value="後の変更"' in stale.text
    with SessionLocal() as db:
        assert db.get(ChangeProposal, proposal_id).title == "先の変更"


def test_metadata_forms_keep_input_and_submitted_version_on_conflict(client):
    headers, _ = login(client)
    table = create_table(client, headers)
    column = create_column(client, headers, table.id)
    value = create_value(client, headers, column.id)
    with SessionLocal() as db:
        db.execute(update(ManagedTable).values(version=2))
        db.execute(update(ManagedColumn).values(version=2))
        db.commit()
    requests = [
        (f"/tables/{table.id}", {
            "schema_name": "public", "physical_table_name": "m_products",
            "logical_table_name": "自分の入力", "status": "draft"}, 1),
        (f"/tables/{table.id}/columns/{column.id}", {
            "physical_column_name": "product_code", "logical_column_name": "自分の入力",
            "data_type": "varchar"}, 1),
        (f"/columns/{column.id}/representative-values/{value.id}", {
            "value": "A", "label": "自分の入力"}, 0),
    ]
    for url, data, version in requests:
        response = client.put(url, headers=headers, data=data | {"version": version})
        assert response.status_code == 400
        assert "他のユーザーによって更新されています" in response.text
        assert 'value="自分の入力"' in response.text
        assert f'name="version" value="{version}"' in response.text
