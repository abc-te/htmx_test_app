import re

import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.models.data_permission import DataPermission
from app.models.managed_table import ManagedTable
from app.models.user import User
from conftest import login

ADMIN_ONLY = ("入力ルールの設定", "変更案はDBへ自動適用されません", "登録操作は取り消せません", "その他の操作", "migration", "SUMIFS")


def help_page(client, login_id):
    client.cookies.clear()
    login(client, login_id)
    response = client.get("/help")
    assert response.status_code == 200
    return response.text


def ids(text):
    found = re.findall(r'\sid="([^"]+)"', text)
    assert len(found) == len(set(found))
    return set(found)


def test_help_shows_basics_to_everyone_and_admin_topics_only_to_admins(client):
    admin, viewer = help_page(client, "admin"), help_page(client, "viewer")
    for text in (admin, viewer):
        for expected in ("まずやってみる", "保存は1行ずつです", "行を消すことはできません", "画面の印の見方", "用語集"):
            assert expected in text
    for expected in ADMIN_ONLY:
        assert expected in admin
        assert expected not in viewer
    assert 'id="admin-' not in viewer


@pytest.mark.parametrize("login_id", ["admin", "viewer"])
def test_help_links_point_to_existing_sections(client, login_id):
    text = help_page(client, login_id)
    links = set(re.findall(r'href="#([^"]+)"', text))
    assert len(links) > 15
    assert links <= ids(text)


def test_help_shows_what_the_user_can_do(client):
    assert "すべての表を編集できます" in help_page(client, "admin")
    assert "使える表がまだありません" in help_page(client, "viewer")
    with SessionLocal() as db:
        viewer = db.scalar(select(User).where(User.login_id == "viewer"))
        for index, (can_view, can_edit, is_active) in enumerate(
            [(True, True, True), (True, False, True), (False, False, True), (True, True, False)]
        ):
            table = ManagedTable(
                schema_name="public", physical_table_name=f"t{index}", logical_table_name=f"表{index}",
                status="approved", is_active=is_active, version=1,
            )
            db.add(table)
            db.flush()
            db.add(DataPermission(user_id=viewer.id, table_id=table.id, can_view=can_view, can_edit=can_edit))
        db.commit()
    text = help_page(client, "viewer")
    assert "編集できる表（1）" in text and "表0" in text
    assert "見るだけの表（1）" in text and "表1" in text
    assert "表2" not in text and "表3" not in text


@pytest.mark.parametrize(
    ("login_id", "path", "anchor"),
    [
        ("admin", "/data-editor", "edit"), ("admin", "/violations", "violations"), ("admin", "/tables", "admin-tables"),
        ("admin", "/audit-logs", "admin-history"), ("admin", "/admin/users", "admin-users"),
        ("admin", "/admin/permissions", "admin-permissions"), ("viewer", "/data-editor", "edit"),
        ("viewer", "/violations", "violations"), ("viewer", "/trends", "trends"), ("admin", "/trends", "trends"),
        ("admin", "/trends/new", "admin-trends"), ("viewer", "/tables", "definitions"), ("admin", "/help", None),
    ],
)
def test_each_screen_links_to_its_help_section(client, login_id, path, anchor):
    sections = ids(help_page(client, login_id))
    links = re.findall(r'class="site-help" href="/help#([^"]+)"', client.get(path).text)
    assert links == ([anchor] if anchor else [])
    assert set(links) <= sections


def test_change_proposal_screens_link_to_the_proposal_section(client):
    headers, _ = login(client)
    from test_tables import create_table

    table = create_table(client, headers)
    page = client.get(f"/tables/{table.id}/change-proposals/new").text
    assert 'href="/help#admin-proposals"' in page


def test_help_page_requires_login(client):
    response = client.get("/help", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
