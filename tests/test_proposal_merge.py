import html
import json
import re

import pytest
from sqlalchemy import select, update

from app.database import SessionLocal
from app.models.change_proposal import ChangeProposal, ChangeProposalSnapshot
from app.models.managed_column import ManagedColumn
from app.services.change_proposal_service import FIELD_LABELS
from app.services.proposal_merge import ProposalMerge, diff_definitions
from conftest import login
from test_columns import create_column
from test_migration_builder import TABLE, col, proposal_data_of
from test_tables import create_table


def definition(*columns, **table):
    return {"table": TABLE | table, "columns": list(columns)}


def merge(base, current, proposed):
    return ProposalMerge(base, current, proposed, FIELD_LABELS)


def names(value):
    return [column["physical_column_name"] for column in value["columns"]]


def test_unrelated_changes_are_kept_without_conflict():
    base = definition(col("a", 1), col("b", 2))
    current = definition(col("a", 1), col("b", 2, remarks="他の人"), col("c", 3))
    result = merge(base, current, definition(col("a", 1, data_length=50), col("b", 2), col("d")))
    assert result.conflicts == []
    assert names(result.merged) == ["a", "b", "d", "c"]
    assert result.merged["columns"][1]["remarks"] == "他の人"


@pytest.mark.parametrize(
    ("current", "proposed", "message"),
    [
        (definition(col("a", 1, data_length=30)), definition(col("a", 1, data_length=50)), "最大文字数が、提案とは別の内容"),
        (definition(col("a", 1, data_type="text")), definition(col("a", 1, data_length=50)), "データ型が変わっています"),
        (definition(col("a2", 1)), definition(col("a", 1, is_nullable=False)), "DBの列名が変わっています"),
        (definition(), definition(col("a", 1, data_length=50)), "今の定義にありません"),
        (definition(col("a", 1, remarks="x")), definition(), "削除候補の列"),
        (definition(col("a", 1), col("n", 2, data_type="integer")), definition(col("a", 1), col("n")), "別の内容で定義"),
        (definition(col("a", 1), col("z", 2)), definition(col("z", 1)), "で使われています"),
        (definition(col("a", 1), physical_table_name="m_y"), definition(col("a", 1), col("n")), "今の値を使います"),
        (definition(col("a", 1), remarks="x"), definition(col("a", 1), remarks="y"), "提案とは別の内容"),
    ],
)
def test_overlapping_changes_conflict(current, proposed, message):
    result = merge(definition(col("a", 1)), current, proposed)
    assert len(result.conflicts) == 1
    assert message in result.conflicts[0]
    if result.error is None:
        # 取り込んだ後は、同じ定義に対して衝突しない。
        assert merge(current, current, result.merged).conflicts == []


@pytest.mark.parametrize(
    ("current", "proposed"),
    [
        (definition(col("a", 1, data_length=50)), definition(col("a", 1, data_length=50))),
        (definition(col("b", 1)), definition(col("b", 1))),
        (definition(col("a", 1), col("n", 2, remarks="x")), definition(col("a", 1), col("n"))),
        (definition(), definition()),
        (definition(col("a", 1, remarks="x")), definition(col("a", 1, data_length=50))),
    ],
)
def test_changes_already_in_the_definition_do_not_conflict(current, proposed):
    assert merge(definition(col("a", 1)), current, proposed).conflicts == []


def test_merge_keeps_the_proposal_on_conflict_and_reports_reflected_changes():
    result = merge(
        definition(col("a", 1), col("b", 2)),
        definition(col("a", 1, data_length=30, unit="個"), col("b", 2, data_length=99), col("c", 3)),
        definition(col("a", 1, data_length=50), col("b", 2, data_length=99)),
    )
    assert result.merged["columns"][0]["data_length"] == 50
    assert result.merged["columns"][0]["unit"] == "個"
    assert result.reflected == ["列 b の最大文字数"]
    diff = diff_definitions(result.current, result.merged)
    assert diff["removed_columns"] == diff["added_columns"] == []
    assert [item["name"] for item in diff["changed_columns"]] == ["a"]


def test_duplicate_names_cannot_be_merged():
    result = merge(definition(col("a", 1)), definition(col("a", 1), col("z", 2)), definition(col("z", 1)))
    assert "z" in result.error


# --- 画面とルート ---------------------------------------------------------


def hidden(page, name):
    return html.unescape(re.search(rf'name="{name}" value="([^"]*)"', page.text).group(1))


def open_form(client, table):
    page = client.get(f"/tables/{table.id}/change-proposals/new")
    return proposal_data_of(page), {key: hidden(page, key) for key in ("base_json", "base_token")}


def submit(client, headers, table, data, base, title="提案"):
    response = client.post(
        f"/tables/{table.id}/change-proposals",
        headers=headers,
        data={"title": title, "proposal_json": json.dumps(data), **base},
    )
    with SessionLocal() as db:
        row = db.scalar(select(ChangeProposal).order_by(ChangeProposal.id.desc()))
    return response, row


def set_status(client, headers, proposal_id, status):
    with SessionLocal() as db:
        version = db.get(ChangeProposal, proposal_id).version
    return client.post(
        f"/change-proposals/{proposal_id}/status", headers=headers, data={"status": status, "version": version}
    )


def add_column(client, headers, table, name):
    response = client.post(
        f"/tables/{table.id}/columns",
        headers=headers,
        data={"physical_column_name": name, "logical_column_name": name, "data_type": "varchar", "is_nullable": "on"},
    )
    assert response.status_code == 200


def set_length(column_id, length):
    with SessionLocal() as db:
        db.execute(update(ManagedColumn).where(ManagedColumn.id == column_id).values(data_length=length))
        db.commit()


def setup(client):
    headers, _ = login(client)
    table = create_table(client, headers)
    column = create_column(client, headers, table.id)
    return headers, table, column


def test_column_added_by_others_does_not_become_a_removal(client):
    headers, table, _ = setup(client)
    data, base = open_form(client, table)
    data["columns"][0]["data_length"] = 50
    # 画面を開いた後、保存の前と後に、他の利用者が列を追加する。
    add_column(client, headers, table, "before_save")
    page, row = submit(client, headers, table, data, base)
    add_column(client, headers, table, "after_save")
    page = client.get(f"/change-proposals/{row.id}")
    assert "削除候補列" not in page.text and "DROP COLUMN" not in page.text
    assert "定義が変わっています" not in page.text
    assert "varchar(50)" in page.text
    assert set_status(client, headers, row.id, "review").status_code == 200
    assert set_status(client, headers, row.id, "approved").status_code == 200


def test_approved_content_does_not_change(client):
    headers, table, column = setup(client)
    data, base = open_form(client, table)
    data["columns"][0]["data_length"] = 50
    _, row = submit(client, headers, table, data, base)
    set_status(client, headers, row.id, "review")
    set_status(client, headers, row.id, "approved")
    ddl = lambda: re.findall(r"<code>(.*?)</code>", client.get(f"/change-proposals/{row.id}").text, re.S)
    approved = ddl()
    assert "承認した時点の内容です" in client.get(f"/change-proposals/{row.id}").text

    # 定義へ反映しても、内容は消えず、衝突の警告も出ない。
    set_length(column.id, 50)
    page = client.get(f"/change-proposals/{row.id}")
    assert ddl() == approved and "varchar(50)" in page.text
    assert "定義が変わっています" not in page.text
    # 別の内容に変わると、内容は保ったまま知らせる。
    set_length(column.id, 70)
    page = client.get(f"/change-proposals/{row.id}")
    assert ddl() == approved
    assert "承認した後に" in page.text and "承認を取り消す" in page.text

    with SessionLocal() as db:
        version = db.get(ChangeProposal, row.id).version
    client.post(
        f"/change-proposals/{row.id}/applications",
        headers=headers,
        data={"revision_id": "r1", "environment": "production", "version": version},
    )
    page = client.get(f"/change-proposals/{row.id}")
    assert ddl() == approved
    assert "定義が変わっています" not in page.text


def test_conflict_stops_review_and_approval_until_merged(client):
    headers, table, column = setup(client)
    data, base = open_form(client, table)
    data["columns"][0]["data_length"] = 50
    _, row = submit(client, headers, table, data, base)
    set_status(client, headers, row.id, "review")
    set_length(column.id, 30)
    add_column(client, headers, table, "other")

    page = client.get(f"/change-proposals/{row.id}")
    assert "最大文字数が、提案とは別の内容" in page.text
    assert "今の定義を取り込む</button>" not in page.text
    assert set_status(client, headers, row.id, "approved").status_code == 409
    set_status(client, headers, row.id, "draft")
    assert set_status(client, headers, row.id, "review").status_code == 409

    page = client.get(f"/change-proposals/{row.id}")
    assert "今の定義を取り込む</button>" in page.text
    assert 'value="review"' not in page.text
    url = f"/change-proposals/{row.id}/rebase"
    assert client.post(url, headers=headers, data={"version": 1}).status_code == 409
    with SessionLocal() as db:
        version = db.get(ChangeProposal, row.id).version
    assert client.post(url, data={"version": version}).status_code == 403
    merged = client.post(url, headers=headers, data={"version": version})
    assert "定義が変わっています" not in merged.text
    assert "<td>30</td><td>50</td>" in merged.text
    assert "削除候補列" not in merged.text and "追加列" not in merged.text
    assert client.post(url, headers=headers, data={"version": version + 1}).status_code == 409
    assert set_status(client, headers, row.id, "review").status_code == 200
    assert set_status(client, headers, row.id, "approved").status_code == 200


def test_approval_can_be_withdrawn(client):
    headers, table, _ = setup(client)
    data, base = open_form(client, table)
    _, row = submit(client, headers, table, data, base)
    set_status(client, headers, row.id, "review")
    set_status(client, headers, row.id, "approved")
    set_status(client, headers, row.id, "draft")
    with SessionLocal() as db:
        saved = db.get(ChangeProposal, row.id)
        assert (saved.status, saved.approved_by, saved.approved_at) == ("draft", None, None)
        assert db.scalars(select(ChangeProposalSnapshot.kind)).all() == ["base"]


def test_base_cannot_be_altered_and_is_kept_on_error(client):
    headers, table, _ = setup(client)
    data, base = open_form(client, table)
    tampered = base | {"base_json": base["base_json"].replace("product_code", "other_code")}
    response, row = submit(client, headers, table, data, tampered)
    assert response.status_code == 400 and "比較元の定義を確認できません" in response.text
    assert row is None
    add_column(client, headers, table, "other")
    response, _ = submit(client, headers, table, data, base, title="")
    assert response.status_code == 400
    assert hidden(response, "base_json") == base["base_json"]
    # 別のテーブルの比較元は使えない。
    other = client.post(
        "/tables",
        headers=headers,
        data={"schema_name": "public", "physical_table_name": "m_other", "logical_table_name": "他", "status": "draft", "is_active": "on"},
    )
    assert other.status_code == 200
    response = client.post(
        f"/tables/{table.id + 1}/change-proposals",
        headers=headers,
        data={"title": "x", "proposal_json": json.dumps({**data, "columns": []}), **base},
    )
    assert "比較元の定義を確認できません" in response.text


def test_proposals_without_base(client):
    headers, table, _ = setup(client)
    data, base = open_form(client, table)
    data["columns"][0]["data_length"] = 50
    _, row = submit(client, headers, table, data, base)
    set_status(client, headers, row.id, "review")

    def forget():
        with SessionLocal() as db:
            for snapshot in db.scalars(select(ChangeProposalSnapshot)):
                db.delete(snapshot)
            db.commit()

    forget()
    page = client.get(f"/change-proposals/{row.id}")
    assert "比較元が保存されていない" in page.text and "varchar(50)" in page.text
    assert set_status(client, headers, row.id, "approved").status_code == 409
    set_status(client, headers, row.id, "draft")
    assert set_status(client, headers, row.id, "review").status_code == 200
    assert set_status(client, headers, row.id, "approved").status_code == 200
    forget()
    assert "承認した時点の内容が保存されていない" in client.get(f"/change-proposals/{row.id}").text


def test_editing_old_proposal_saves_the_base_shown_on_the_form(client):
    headers, table, _ = setup(client)
    data, base = open_form(client, table)
    _, row = submit(client, headers, table, data, base)
    assert 'name="base_json"' not in client.get(f"/change-proposals/{row.id}/edit").text
    with SessionLocal() as db:
        db.delete(db.scalar(select(ChangeProposalSnapshot)))
        db.commit()
    page = client.get(f"/change-proposals/{row.id}/edit")
    fields = {key: hidden(page, key) for key in ("base_json", "base_token")}
    add_column(client, headers, table, "later")
    saved = client.put(
        f"/change-proposals/{row.id}",
        headers=headers,
        data={"title": "x", "version": row.version, "proposal_json": json.dumps(proposal_data_of(page)), **fields},
    )
    assert saved.status_code == 200
    with SessionLocal() as db:
        stored = db.scalar(select(ChangeProposalSnapshot))
        assert [item["physical_column_name"] for item in stored.data["columns"]] == ["product_code"]
    assert "削除候補列" not in client.get(f"/change-proposals/{row.id}").text


def test_viewer_cannot_merge(client):
    headers, table, _ = setup(client)
    data, base = open_form(client, table)
    _, row = submit(client, headers, table, data, base)
    viewer_headers, _ = login(client, "viewer")
    assert client.post(f"/change-proposals/{row.id}/rebase", headers=viewer_headers, data={"version": 1}).status_code == 403
