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
            "description": "製品マスタで使用するコード",
            "data_type": "varchar",
            "is_nullable": "",
        },
    )
    assert response.status_code == 200
    assert "showToast" in response.headers["hx-trigger"]
    assert "HX-Retarget".lower() in response.headers
    assert "値の候補" in response.text
    assert "代表値" not in response.text
    assert "製品マスタで使用するコード" in response.text
    assert "無効化" not in response.text
    with SessionLocal() as db:
        return db.scalar(select(ManagedColumn).where(ManagedColumn.physical_column_name == "product_code"))


def test_column_crud_duplicate_required_and_lock(client):
    headers, _ = login(client)
    table = create_table(client, headers)
    assert client.get(f"/tables/{table.id}/columns").status_code == 200
    column = create_column(client, headers, table.id)

    edit_page = client.get(f"/tables/{table.id}/columns/{column.id}/edit")
    assert edit_page.status_code == 200
    assert "基本情報" in edit_page.text
    assert "制約・状態" in edit_page.text
    assert "入力・表示の詳細設定" in edit_page.text
    assert 'class="column-edit-section column-edit-calculation"' in edit_page.text
    assert 'class="column-edit-foreign"' in edit_page.text

    update = client.put(
        f"/tables/{table.id}/columns/{column.id}",
        headers=headers,
        data={
            "physical_column_name": "product_code",
            "logical_column_name": "製品コード改",
            "data_type": "varchar",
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
    assert disabled.status_code == 405


def test_long_formula_is_collapsed_in_the_column_list(client):
    headers, _ = login(client)
    table = create_table(client, headers)
    create_column(client, headers, table.id)
    formula = 'IF([product_code] = "A", "1", "2")'
    response = client.post(
        f"/tables/{table.id}/columns",
        headers=headers,
        data={
            "physical_column_name": "rank", "logical_column_name": "ランク", "data_type": "varchar",
            "column_kind": "calculated", "calculation_formula": formula,
        },
    )
    assert response.status_code == 200
    assert "<summary>式を見る</summary>" in response.text
    assert response.text.count("<summary>式を見る</summary>") == 1
