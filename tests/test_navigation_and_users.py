import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.models.audit_log import AuditLog
from app.models.user import User
from conftest import login


def get_user(login_id):
    with SessionLocal() as db:
        return db.scalar(select(User).where(User.login_id == login_id))


def test_login_and_root_open_data_editor(client):
    response = client.post("/login", data={"login_id": "admin", "password": "password"}, follow_redirects=False)
    assert response.headers["location"] == "/data-editor"
    assert client.get("/", follow_redirects=False).headers["location"] == "/data-editor"


@pytest.mark.parametrize(
    ("path", "current"),
    [
        ("/data-editor", ""), ("/trends", ""), ("/help", ""), ("/tables", "テーブル定義"), ("/audit-logs", "変更履歴"),
        ("/admin/users", "ユーザー"), ("/admin/permissions", "権限"),
    ],
)
def test_all_pages_share_header(client, path, current):
    login(client)
    text = client.get(path).text
    header = text.split('<header class="site-header">')[1].split("</header>")[0]
    for href in ("/data-editor", "/tables", "/audit-logs", "/admin/users", "/admin/permissions", "/help"):
        assert f'href="{href}"' in header
    assert 'action="/logout"' in header
    assert header.count('aria-current="page"') == 1
    assert (f"管理：{current}" in header) is bool(current)


def test_viewer_header_hides_admin_menu(client):
    login(client, "viewer")
    for path in ("/data-editor", "/tables"):
        header = client.get(path).text.split('<header class="site-header">')[1].split("</header>")[0]
        assert 'href="/tables"' in header
        assert "/admin/" not in header and "/audit-logs" not in header


def test_header_logout_works_from_data_editor(client):
    login(client)
    token = client.get("/data-editor").text.split('name="csrf_token" value="')[1].split('"')[0]
    assert client.post("/logout", data={"csrf_token": token}, follow_redirects=False).status_code == 303
    assert client.get("/data-editor", follow_redirects=False).headers["location"] == "/login"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"login_id": " viewer "}, "このログインIDは既に使われています。"),
        ({"login_id": ""}, "必須項目です。"),
        ({"login_id": "a" * 65}, "64文字以内"),
        ({"password": ""}, "必須項目です。"),
        ({"role": "owner"}, "権限を選んでください。"),
    ],
)
def test_user_creation_errors_are_shown(client, changes, message):
    headers, _ = login(client)
    data = {"login_id": "new", "display_name": "新しい人", "password": "secret-value", "role": "readonly"} | changes
    response = client.post("/admin/users", headers=headers, data=data)
    assert response.status_code == 400
    assert message in response.text
    assert 'value="新しい人"' in response.text
    assert "secret-value" not in response.text
    assert get_user("new") is None


def test_user_creation_disable_and_enable(client):
    headers, _ = login(client)
    htmx = headers | {"HX-Request": "true"}
    created = client.post(
        "/admin/users", headers=htmx,
        data={"login_id": "new", "display_name": "新しい人", "password": "pw", "role": "readonly"},
    )
    assert created.status_code == 200 and "showToast" in created.headers["hx-trigger"]
    row = get_user("new")
    page = client.get("/admin/users").text
    assert f'hx-post="/admin/users/{row.id}/disable" hx-confirm=' in page

    assert client.post(f"/admin/users/{row.id}/disable", headers=htmx).status_code == 200
    assert get_user("new").is_active is False
    assert f'hx-post="/admin/users/{row.id}/enable"' in client.get("/admin/users").text
    assert client.post(f"/admin/users/{row.id}/enable", headers=htmx).status_code == 200
    assert get_user("new").is_active is True
    with SessionLocal() as db:
        logs = db.scalars(select(AuditLog).where(AuditLog.entity_type == "user").order_by(AuditLog.id)).all()
        assert [log.operation for log in logs] == ["INSERT", "DISABLE", "RESTORE"]
        assert all("password_hash" not in log.after_data for log in logs)


def test_admin_cannot_disable_or_demote_self(client):
    headers, _ = login(client)
    row = get_user("admin")
    assert f"/admin/users/{row.id}/disable" not in client.get("/admin/users").text
    disabled = client.post(f"/admin/users/{row.id}/disable", headers=headers)
    assert disabled.status_code == 400 and "自分自身は無効にできません" in disabled.text
    demoted = client.put(
        f"/admin/users/{row.id}", headers=headers,
        data={"display_name": "Admin", "role": "readonly", "is_active": "true"},
    )
    assert demoted.status_code == 400
    unchanged = get_user("admin")
    assert unchanged.is_active is True and unchanged.role == "admin"


def test_viewer_cannot_manage_users(client):
    headers, _ = login(client, "viewer")
    row = get_user("disabled")
    assert client.get("/admin/users").status_code == 403
    assert client.post(f"/admin/users/{row.id}/enable", headers=headers).status_code == 403
    assert client.post(f"/admin/users/{row.id}/disable", headers=headers).status_code == 403
    assert client.post("/admin/users", headers=headers, data={"login_id": "x"}).status_code == 403
    assert get_user("disabled").is_active is False
