import asyncio

import pytest
from sqlalchemy import select, text, update

from app.database import SessionLocal
from app.models.audit_log import AuditLog
from app.models.change_proposal import ChangeProposal
from app.models.data_permission import DataPermission
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.session import UserSession
from app.models.user import User
from app.services.auth_service import AuthService
from app.services.data_change_events import DataChangeHub
from app.services.data_editor_service import DataEditorService
from conftest import login
from test_reference_permissions import grant, load, tables  # noqa: F401
from test_tables import create_table


def test_hub_notifies_only_watchers_and_merges_events():
    async def scenario():
        hub = DataChangeHub()
        await hub.start("sqlite://")
        with hub.subscribe({1, 2}) as first, hub.subscribe({3}) as second:
            hub.receive('{"table_id": 1, "changed_by": 9}')
            hub.receive('{"table_id": 1, "changed_by": 9}')
            hub.receive('{"table_id": 4, "changed_by": 9}')
            hub.receive("broken")
            assert await first.get(0.1) == [{"table_id": 1, "changed_by": 9}]
            assert await first.get(0.01) == []
            assert await second.get(0.01) == []
            hub.resync()
            assert await second.get(0.1) == [{"resync": True}]
        assert hub.subscriber_count == 0
        await hub.stop()

    asyncio.run(scenario())


def test_publish_is_delivered_after_commit_only():
    async def scenario():
        hub = DataChangeHub()
        await hub.start("sqlite://")
        with hub.subscribe({1}) as subscription:
            with SessionLocal() as db:
                db.execute(text("select 1"))
                hub.publish(db, 1, 5)
                assert await subscription.get(0.05) == []
                db.commit()
                assert await subscription.get(0.5) == [{"table_id": 1, "changed_by": 5}]
            with SessionLocal() as db:
                db.execute(text("select 1"))
                hub.publish(db, 1, 5)
                db.rollback()
                db.execute(text("select 1"))
                db.commit()
                assert await subscription.get(0.05) == []
        await hub.stop()

    asyncio.run(scenario())


def related(user_login, table_id):
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.login_id == user_login))
        return DataEditorService(db).related_table_ids(table_id, user)


def test_watched_tables_follow_references_and_permissions(client, tables):  # noqa: F811
    equipments, departments = tables
    assert related("admin", equipments) == {equipments, departments}
    assert related("admin", departments) == {departments}
    grant(equipments)
    assert related("viewer", equipments) == {equipments}
    grant(departments)
    assert related("viewer", equipments) == {equipments, departments}


def test_event_stream_requires_login_and_permission(client, tables):  # noqa: F811
    equipments, _ = tables
    url = f"/api/data-editor/events?table_id={equipments}"
    assert client.get(url).status_code == 401
    login(client, "viewer")
    assert client.get(url).status_code == 403
    assert client.get("/api/data-editor/events").status_code == 422


def test_last_access_is_not_written_on_every_request(client):
    _, session_id = login(client)

    def accessed():
        with SessionLocal() as db:
            return db.scalar(select(UserSession.last_accessed_at).where(UserSession.session_id == session_id))

    client.get("/tables")
    first = accessed()
    client.get("/tables")
    assert accessed() == first
    with SessionLocal() as db:
        db.execute(update(UserSession).values(last_accessed_at=first.replace(year=2020)))
        db.commit()
        assert AuthService(db).current_user(session_id) is not None
    assert accessed().year != 2020


# ---- version列のないテーブル

@pytest.fixture
def plain_table(client):
    with SessionLocal() as db:
        db.execute(text("DROP TABLE IF EXISTS t_plain"))
        db.execute(text("CREATE TABLE t_plain (id INTEGER PRIMARY KEY, name VARCHAR(50), secret VARCHAR(50))"))
        db.execute(text("INSERT INTO t_plain VALUES (1, 'A', 'x'), (2, 'B', 'y')"))
        table = ManagedTable(
            schema_name="public", physical_table_name="t_plain", logical_table_name="versionなし",
            status="approved", is_active=True, version=1,
        )
        db.add(table)
        db.flush()
        db.add_all([
            ManagedColumn(
                table_id=table.id, physical_column_name=name, logical_column_name=name, data_type="varchar",
                is_primary_key=name == "id", is_active=True, version=1,
            )
            for name in ("id", "name", "secret")
        ])
        db.commit()
        table_id = table.id
    yield table_id
    with SessionLocal() as db:
        db.execute(text("DROP TABLE t_plain"))
        db.commit()


def put(client, headers, table_id, row, values):
    return client.put(
        f"/api/data-editor/tables/{table_id}/rows", headers=headers,
        json={"key": {"id": row["id"]}, "version": row["version"], "values": values},
    )


def test_conflicts_are_detected_without_version_column(client, plain_table):
    headers, _ = login(client)
    _, data, columns = load(client, plain_table)
    row = data["rows"][0]
    assert isinstance(row["version"], str) and "version" not in columns

    updated = put(client, headers, plain_table, row, {"name": "A2"})
    assert updated.status_code == 200
    assert updated.json()["version"] != row["version"]
    stale = put(client, headers, plain_table, row, {"secret": "z"})
    assert stale.status_code == 409
    current = stale.json()["detail"]["current"]
    assert current["name"] == "A2"
    assert put(client, headers, plain_table, current, {"secret": "z"}).status_code == 200
    assert put(client, headers, plain_table, {"id": 2, "version": None}, {"name": "B2"}).status_code == 409


def test_row_token_does_not_reveal_hidden_columns(client, plain_table):
    with SessionLocal() as db:
        viewer = db.scalar(select(User.id).where(User.login_id == "viewer"))
        db.add(DataPermission(
            user_id=viewer, table_id=plain_table, can_view=True, can_edit=True,
            visible_columns=["id", "name"], editable_columns=["name"],
        ))
        db.commit()
    headers, _ = login(client, "viewer")
    _, data, _ = load(client, plain_table)
    row = data["rows"][0]
    assert set(row) == {"id", "name", "version"}
    # 見えない列の変更も競合として検知する。
    with SessionLocal() as db:
        db.execute(text("UPDATE t_plain SET secret = 'changed' WHERE id = 1"))
        db.commit()
    stale = put(client, headers, plain_table, row, {"name": "N"})
    assert stale.status_code == 409
    assert set(stale.json()["detail"]["current"]) == {"id", "name", "version"}


def test_csv_and_revert_detect_conflicts_without_version_column(client, plain_table):
    headers, _ = login(client)
    exported = client.get(f"/api/data-editor/tables/{plain_table}/export").text
    assert exported.splitlines()[0].endswith("version")

    def send(content, dry_run):
        return client.post(
            f"/api/data-editor/tables/{plain_table}/import?dry_run={dry_run}", headers=headers,
            files={"file": ("a.csv", content, "text/csv")},
        ).json()

    changed = exported.replace(",A,", ",A-csv,")
    assert send(changed, "false")["applied"] is True
    again = send(changed, "false")
    assert again["applied"] is False and "更新しています" in again["errors"][0]["message"]
    assert send("id,name\n1,X\n", "false")["applied"] is False

    with SessionLocal() as db:
        audit_id = db.scalar(select(AuditLog.id).where(AuditLog.operation == "IMPORT").order_by(AuditLog.id))
    row = load(client, plain_table)[1]["rows"][0]
    put(client, headers, plain_table, row, {"name": "後の更新"})
    assert client.post(f"/api/audit-logs/{audit_id}/revert", headers=headers).status_code == 409


# ---- 管理画面

def test_disable_requires_current_version(client):
    headers, _ = login(client)
    table = create_table(client, headers)
    for query in ("", "?version=0"):
        stale = client.delete(f"/tables/{table.id}{query}", headers=headers, follow_redirects=False)
        assert stale.status_code == 409
    page = client.get(f"/tables/{table.id}").text
    assert f'hx-delete="/tables/{table.id}?version={table.version}"' in page
    disabled = client.delete(f"/tables/{table.id}?version={table.version}", headers=headers, follow_redirects=False)
    assert disabled.status_code == 303


def test_proposal_status_requires_current_version_and_is_audited(client):
    headers, _ = login(client)
    table = create_table(client, headers)
    proposal = '{"table": {"schema_name": "public", "physical_table_name": "m_products"}, "columns": []}'
    client.post(f"/tables/{table.id}/change-proposals", headers=headers, data={"title": "案", "proposal_json": proposal})
    url = "/change-proposals/1"
    assert client.post(f"{url}/status", headers=headers, data={"status": "review"}).status_code == 409
    assert 'name="version" value="1"' in client.get(url).text
    client.post(f"{url}/status", headers=headers, data={"status": "review", "version": 1})
    stale = client.post(f"{url}/status", headers=headers, data={"status": "approved", "version": 1})
    assert stale.status_code == 409 and "他のユーザーによって更新されています" in stale.text
    client.post(f"{url}/status", headers=headers, data={"status": "approved", "version": 2})
    stale = client.post(f"{url}/applications", headers=headers, data={"revision_id": "r1", "version": 2})
    assert stale.status_code == 400 and "他のユーザーによって更新されています" in stale.text
    client.post(f"{url}/applications", headers=headers, data={"revision_id": "r1", "version": 3})
    with SessionLocal() as db:
        assert db.get(ChangeProposal, 1).status == "applied"
    logs = client.get("/api/audit-logs?entity_type=change_proposal").json()
    assert [item["operation"] for item in logs["items"]] == ["UPDATE", "UPDATE", "UPDATE", "INSERT"]
    assert logs["items"][0]["entity_label"] == "変更案"
    assert logs["items"][0]["table_label"] == "製品マスタ"
