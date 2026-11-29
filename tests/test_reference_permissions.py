import pytest
from sqlalchemy import select, update

from app.database import SessionLocal
from app.models.data_permission import DataPermission
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.masters.department import Department
from app.models.masters.equipment import Equipment
from app.models.user import User
from conftest import login

HIDDEN = "（閲覧権限なし）"
SECRET = "秘密の部署名"


@pytest.fixture
def tables(client):
    with SessionLocal() as db:
        def add(name, columns):
            table = ManagedTable(
                schema_name="public", physical_table_name=name, logical_table_name=name,
                status="approved", is_active=True, version=1,
            )
            db.add(table)
            db.flush()
            for order, (column, options) in enumerate(columns):
                db.add(ManagedColumn(
                    table_id=table.id, physical_column_name=column, logical_column_name=column,
                    data_type="varchar", is_primary_key=column == "id", sort_order=order,
                    is_active=True, version=1, **options,
                ))
            return table.id

        departments = add("m_departments", [("id", {}), ("code", {}), ("name", {})])
        equipments = add("m_equipments", [
            ("id", {}), ("code", {}), ("name", {}),
            ("department_code", {
                "is_foreign_key": True, "foreign_table_name": "m_departments", "foreign_column_name": "code",
            }),
            ("department_name", {
                "column_kind": "calculated",
                "calculation_formula": 'LOOKUP("m_departments", "code", [department_code], "name")',
            }),
            ("label", {"column_kind": "calculated", "calculation_formula": 'CONCAT([code], "!")'}),
        ])
        db.add(Department(code="D1", name=SECRET, department_level=1, is_active=True, version=1))
        db.add(Department(code="D2", name="別の部署", department_level=1, is_active=True, version=1))
        db.add(Equipment(code="E1", name="設備", department_code="D1", is_active=True, version=1))
        db.commit()
        return equipments, departments


def grant(table_id, can_view=True, visible=()):
    with SessionLocal() as db:
        viewer = db.scalar(select(User.id).where(User.login_id == "viewer"))
        db.add(DataPermission(
            user_id=viewer, table_id=table_id, can_view=can_view, can_edit=can_view,
            visible_columns=list(visible), editable_columns=["name", "department_code"] if can_view else [],
        ))
        db.commit()


def load(client, table_id):
    response = client.get(f"/api/data-editor/tables/{table_id}")
    assert response.status_code == 200
    data = response.json()
    return response.text, data, {column["name"]: column for column in data["columns"]}


@pytest.mark.parametrize("target", ["no_permission", "hidden_table", "hidden_result", "hidden_key"])
def test_lookup_values_are_hidden_without_permission(client, tables, target):
    equipments, departments = tables
    grant(equipments)
    if target == "hidden_table":
        grant(departments, can_view=False)
    elif target == "hidden_result":
        grant(departments, visible=["id", "code"])
    elif target == "hidden_key":
        grant(departments, visible=["id", "name"])
    headers, _ = login(client, "viewer")

    text, data, columns = load(client, equipments)
    assert SECRET not in text
    row = data["rows"][0]
    assert row["department_name"] == HIDDEN
    assert row["label"] == "E1!"
    assert columns["department_name"]["restricted"] is True
    assert columns["label"]["restricted"] is False
    assert data["lookup_maps"] == {}

    exported = client.get(f"/api/data-editor/tables/{equipments}/export").text
    assert SECRET not in exported and HIDDEN in exported

    url = f"/api/data-editor/tables/{equipments}/rows"
    saved = client.put(url, headers=headers, json={"key": {"id": row["id"]}, "version": 1, "values": {"name": "更新"}})
    assert saved.status_code == 200 and SECRET not in saved.text
    conflict = client.put(url, headers=headers, json={"key": {"id": row["id"]}, "version": 1, "values": {"name": "競合"}})
    assert conflict.status_code == 409 and SECRET not in conflict.text
    created = client.post(url, headers=headers, json={"values": {"name": "新規", "department_code": "D1"}})
    assert SECRET not in created.text


def test_foreign_key_options_follow_target_permission(client, tables):
    equipments, departments = tables
    grant(equipments)
    headers, _ = login(client, "viewer")
    _, data, columns = load(client, equipments)
    column = columns["department_code"]
    assert column["options"] == [] and column["options_restricted"] is True

    # 選択肢は出さないが、参照先の存在はサーバーで検証する。
    url = f"/api/data-editor/tables/{equipments}/rows"
    body = {"key": {"id": data["rows"][0]["id"]}, "version": 1}
    assert client.put(url, headers=headers, json=body | {"values": {"department_code": "NONE"}}).status_code == 422
    assert client.put(url, headers=headers, json=body | {"values": {"department_code": "D2"}}).status_code == 200


def test_foreign_key_label_is_hidden_when_only_key_is_visible(client, tables):
    equipments, departments = tables
    grant(equipments)
    grant(departments, visible=["id", "code"])
    login(client, "viewer")
    _, _, columns = load(client, equipments)
    assert columns["department_code"]["options"] == [
        {"value": "D1", "label": "D1"}, {"value": "D2", "label": "D2"},
    ]
    assert columns["department_code"]["options_restricted"] is False


@pytest.mark.parametrize("login_id", ["viewer", "admin"])
def test_permitted_users_see_reference_values(client, tables, login_id):
    equipments, departments = tables
    grant(equipments)
    grant(departments)
    login(client, login_id)
    _, data, columns = load(client, equipments)
    assert data["rows"][0]["department_name"] == SECRET
    assert columns["department_name"]["restricted"] is False
    assert columns["department_code"]["options"][0] == {"value": "D1", "label": SECRET}


def test_permission_is_checked_against_the_referenced_schema(client, tables):
    equipments, departments = tables
    grant(equipments)
    with SessionLocal() as db:
        # 同名の別スキーマのテーブルへの権限では、参照先の値を見られない。
        other = ManagedTable(
            schema_name="other", physical_table_name="m_departments", logical_table_name="別スキーマ",
            status="approved", is_active=True, version=1,
        )
        db.add(other)
        db.flush()
        db.add_all([
            ManagedColumn(
                table_id=other.id, physical_column_name=name, logical_column_name=name,
                data_type="varchar", is_active=True, version=1,
            )
            for name in ("id", "code", "name")
        ])
        db.commit()
        other_id = other.id
    grant(other_id)
    login(client, "viewer")
    text, _, _ = load(client, equipments)
    assert SECRET not in text


def test_removed_target_definition_hides_values(client, tables):
    equipments, departments = tables
    grant(equipments)
    grant(departments)
    with SessionLocal() as db:
        db.execute(update(ManagedTable).where(ManagedTable.id == departments).values(is_active=False))
        db.commit()
    login(client, "viewer")
    text, data, columns = load(client, equipments)
    assert SECRET not in text
    assert columns["department_code"]["options"] == []
