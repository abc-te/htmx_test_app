import pytest
from sqlalchemy import select, update

from app.database import SessionLocal
from app.models.audit_log import AuditLog
from app.models.input_rule import InputRule
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.masters.department import Department
from app.services.data_editor_service import DataEditorService
from conftest import login

LEVEL_RULE = (
    '[department_level] = LOOKUP("m_departments", "code", [parent_department_code], "department_level") + 1'
)


@pytest.fixture
def departments(client):
    with SessionLocal() as db:
        table = ManagedTable(
            schema_name="public", physical_table_name="m_departments",
            logical_table_name="部署", status="approved", is_active=True, version=1,
        )
        db.add(table)
        db.flush()
        columns = {}
        for order, (name, data_type) in enumerate(
            [("id", "bigint"), ("code", "varchar"), ("name", "varchar"),
             ("parent_department_code", "varchar"), ("department_level", "integer")]
        ):
            columns[name] = ManagedColumn(
                table_id=table.id, physical_column_name=name, logical_column_name=name,
                data_type=data_type, is_primary_key=name == "id", is_unique=name in {"id", "code"},
                sort_order=order, is_active=True, version=1,
            )
        db.add_all(columns.values())
        db.add_all([
            Department(code="D1", name="本部", department_level=1, is_active=True, version=1),
            Department(code="D2", name="部", parent_department_code="D1", department_level=2, is_active=True, version=1),
        ])
        db.commit()
        return table.id, {name: column.id for name, column in columns.items()}


def rule_form(columns, **overrides):
    return {
        "name": "階層", "target_column_id": columns["department_level"],
        "expression": LEVEL_RULE, "message": "親部署の1つ下の階層にしてください。",
    } | overrides


def add_rule(client, headers, departments, activate=True, **overrides):
    table_id, columns = departments
    response = client.post(
        f"/tables/{table_id}/input-rules", headers=headers, data=rule_form(columns, **overrides)
    )
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        rule = db.scalars(select(InputRule).order_by(InputRule.id.desc())).first()
    if activate:
        assert set_status(client, headers, rule, "active").status_code == 200
    return rule.id


def set_status(client, headers, rule, status, **extra):
    return client.post(
        f"/tables/{rule.table_id}/input-rules/{rule.id}/status", headers=headers,
        data={"status": status, "version": rule.version} | extra,
    )


def get_rule(rule_id):
    with SessionLocal() as db:
        return db.get(InputRule, rule_id)


def put_row(client, headers, table_id, row_id, version, values):
    return client.put(
        f"/api/data-editor/tables/{table_id}/rows", headers=headers,
        json={"key": {"id": row_id}, "version": version, "values": values},
    )


def department(code):
    with SessionLocal() as db:
        return db.scalar(select(Department).where(Department.code == code))


def test_rule_blocks_create_and_update(client, departments):
    headers, _ = login(client)
    add_rule(client, headers, departments)
    table_id, _ = departments
    url = f"/api/data-editor/tables/{table_id}/rows"
    values = {"code": "D3", "name": "課", "parent_department_code": "D2", "department_level": 2}

    rejected = client.post(url, headers=headers, json={"values": values})
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["fields"] == {"department_level": "親部署の1つ下の階層にしてください。"}
    assert department("D3") is None

    created = client.post(url, headers=headers, json={"values": values | {"department_level": 3}})
    assert created.status_code == 200
    row = created.json()
    assert put_row(client, headers, table_id, row["id"], 1, {"department_level": 5}).status_code == 422
    unchanged = department("D3")
    assert (unchanged.department_level, unchanged.version) == (3, 1)
    # 対象列でなくても、式が参照する列の変更で判定する。
    assert put_row(client, headers, table_id, row["id"], 1, {"parent_department_code": "D1"}).status_code == 422
    with SessionLocal() as db:
        logs = db.scalars(select(AuditLog).where(AuditLog.entity_type == "data:public.m_departments")).all()
        assert [log.operation for log in logs] == ["INSERT"]

    payload = client.get(f"/api/data-editor/tables/{table_id}").json()
    rules = {column["name"]: column["rules"] for column in payload["columns"]}
    assert rules["department_level"] == ["親部署の1つ下の階層にしてください。"]
    assert rules["name"] == []


def test_existing_violation_allows_unrelated_edit_and_requires_confirmation(client, departments):
    headers, _ = login(client)
    table_id, _ = departments
    with SessionLocal() as db:
        db.execute(update(Department).where(Department.code == "D2").values(department_level=4))
        db.commit()
    rule = get_rule(add_rule(client, headers, departments, activate=False))

    checked = client.post(f"/tables/{table_id}/input-rules/{rule.id}/check", headers=headers)
    assert "2行中 1行が違反" in checked.text
    unconfirmed = set_status(client, headers, rule, "active")
    assert "違反を確認して有効にする" in unconfirmed.text
    assert get_rule(rule.id).status == "draft"
    set_status(client, headers, rule, "active", confirmed="true")
    assert get_rule(rule.id).status == "active"

    row = department("D2")
    assert put_row(client, headers, table_id, row.id, 1, {"name": "改称", "department_level": 4}).status_code == 200
    assert put_row(client, headers, table_id, row.id, 2, {"department_level": 5}).status_code == 422
    assert put_row(client, headers, table_id, row.id, 2, {"department_level": 2}).status_code == 200


def test_csv_preview_and_import_apply_rules_to_final_state(client, departments):
    headers, _ = login(client)
    add_rule(client, headers, departments)
    table_id, _ = departments

    def send(text, dry_run):
        return client.post(
            f"/api/data-editor/tables/{table_id}/import?dry_run={dry_run}", headers=headers,
            files={"file": ("d.csv", text, "text/csv")},
        ).json()

    header = "id,code,name,parent_department_code,department_level,version\n"
    # 親が後の行にあっても、全行を反映した状態で判定する。
    valid = header + ",D4,課,D3,3,\n,D3,部,D1,2,\n"
    preview = send(valid, "true")
    assert preview["errors"] == [] and preview["insert_count"] == 2
    assert department("D3") is None

    invalid = header + ",D4,課,D3,3,\n,D3,部,D1,3,\n"
    for dry_run in ("true", "false"):
        result = send(invalid, dry_run)
        assert result["applied"] is False
        assert [error["line"] for error in result["errors"]] == [2, 3]
        assert department("D3") is None

    assert send(valid, "false")["applied"] is True
    assert department("D4").department_level == 3

    row = department("D2")
    duplicate = send(header + f"{row.id},D2,A,D1,2,1\n{row.id},D2,B,D1,2,1\n", "true")
    assert "主キーが重複" in duplicate["errors"][0]["message"]


def test_revert_is_rejected_when_old_value_breaks_rule(client, departments):
    headers, _ = login(client)
    table_id, _ = departments
    with SessionLocal() as db:
        db.execute(update(Department).where(Department.code == "D2").values(department_level=4))
        db.commit()
    row = department("D2")
    assert put_row(client, headers, table_id, row.id, 1, {"department_level": 2}).status_code == 200
    add_rule(client, headers, departments)
    with SessionLocal() as db:
        audit_id = db.scalar(select(AuditLog.id).where(AuditLog.entity_type.like("data:%")))
    assert client.post(f"/api/audit-logs/{audit_id}/revert", headers=headers).status_code == 422
    assert department("D2").department_level == 2


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ("[department_level] + 1", "真偽になる式"),
        ("[unknown] > 1", "存在する通常列だけ"),
        ("ISBLANK([code])", "対象列"),
        ("[department_level] >", "数式の構文"),
        ('[department_level] > LOOKUP("missing", "code", [code], "id")', "管理対象から特定できません"),
        ('[department_level] > LOOKUP("m_departments", "code", [code], "nope")', "参照先に列がありません"),
        ('[department_level] > LOOKUP("m_departments", "name", [name], "id")', "一意制約"),
        ('[department_level] > LOOKUP("m_departments", "code", [id], "id")', "型が異なります"),
    ],
)
def test_invalid_rule_definitions_are_rejected(client, departments, expression, message):
    headers, _ = login(client)
    table_id, columns = departments
    response = client.post(
        f"/tables/{table_id}/input-rules", headers=headers, data=rule_form(columns, expression=expression)
    )
    assert response.status_code == 400
    assert message in response.text
    with SessionLocal() as db:
        assert db.scalar(select(InputRule)) is None


def test_rule_lifecycle_lock_and_audit(client, departments):
    headers, _ = login(client)
    table_id, columns = departments
    rule_id = add_rule(client, headers, departments)
    url = f"/tables/{table_id}/input-rules/{rule_id}"
    rule = get_rule(rule_id)
    edited = client.put(url, headers=headers, data=rule_form(columns, name="改", version=rule.version))
    assert edited.status_code == 400 and "作成中のルールだけ" in edited.text

    assert set_status(client, headers, rule, "draft").status_code == 400
    assert set_status(client, headers, rule, "disabled").status_code == 200
    assert set_status(client, headers, rule, "draft").status_code == 400  # 古いversion
    assert put_row(client, headers, table_id, department("D2").id, 1, {"department_level": 5}).status_code == 200

    assert set_status(client, headers, get_rule(rule_id), "draft").status_code == 200
    rule = get_rule(rule_id)
    assert client.put(url, headers=headers, data=rule_form(columns, name="改", version=rule.version)).status_code == 200
    assert get_rule(rule_id).name == "改"
    logs = client.get("/api/audit-logs?entity_type=input_rule").json()
    assert logs["total"] == 5
    assert logs["items"][0]["entity_label"] == "入力ルール"


def test_column_used_by_rule_cannot_be_renamed(client, departments):
    headers, _ = login(client)
    add_rule(client, headers, departments)
    table_id, columns = departments
    response = client.put(
        f"/tables/{table_id}/columns/{columns['code']}", headers=headers,
        data={"physical_column_name": "code2", "logical_column_name": "code", "data_type": "varchar", "version": 1},
    )
    assert response.status_code == 400
    assert "入力ルールで使用中です" in response.text


def test_viewer_can_see_but_not_manage_rules(client, departments):
    headers, _ = login(client)
    rule = get_rule(add_rule(client, headers, departments))
    table_id, columns = departments
    headers, _ = login(client, "viewer")
    page = client.get(f"/tables/{table_id}")
    assert "親部署の1つ下の階層にしてください。" in page.text
    assert "ルールを追加" not in page.text
    url = f"/tables/{table_id}/input-rules"
    assert client.get(f"{url}/new").status_code == 403
    assert client.post(url, headers=headers, data=rule_form(columns)).status_code == 403
    assert client.post(f"{url}/{rule.id}/check", headers=headers).status_code == 403
    assert set_status(client, headers, rule, "disabled").status_code == 403


def test_update_between_read_and_write_is_detected(client, departments, monkeypatch):
    headers, _ = login(client)
    table_id, _ = departments
    row = department("D2")
    original = DataEditorService._write_values

    def update_by_other_user(self, *args, **kwargs):
        with SessionLocal() as db:
            db.execute(update(Department).where(Department.id == row.id).values(name="先の更新", version=2))
            db.commit()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(DataEditorService, "_write_values", update_by_other_user)
    assert put_row(client, headers, table_id, row.id, 1, {"name": "後の更新"}).status_code == 409
    assert department("D2").name == "先の更新"


def test_metadata_update_between_read_and_write_is_detected(client, departments, monkeypatch):
    headers, _ = login(client)
    table_id, _ = departments
    from app.services.table_metadata_service import TableMetadataService

    original = TableMetadataService.normalize

    def update_by_other_user(self, form):
        with SessionLocal() as db:
            db.execute(update(ManagedTable).where(ManagedTable.id == table_id).values(version=2))
            db.commit()
        return original(self, form)

    monkeypatch.setattr(TableMetadataService, "normalize", update_by_other_user)
    response = client.put(
        f"/tables/{table_id}", headers=headers,
        data={"schema_name": "public", "physical_table_name": "m_departments",
              "logical_table_name": "後の更新", "status": "approved", "is_active": "on", "version": 1},
    )
    assert response.status_code == 409
    assert "showToast" in response.headers["hx-trigger"]
    with SessionLocal() as db:
        assert db.get(ManagedTable, table_id).logical_table_name == "部署"
