import html
import json

from sqlalchemy import select

from app.database import SessionLocal
from app.models.change_proposal import ChangeProposal, MigrationApplication
from conftest import login
from test_columns import create_column
from test_tables import create_table


def test_change_proposal_diff_ddl_template_and_application(client):
    headers, _ = login(client)
    table = create_table(client, headers)
    create_column(client, headers, table.id)

    new_page = client.get(f"/tables/{table.id}/change-proposals/new")
    assert new_page.status_code == 200
    assert "変更案JSON" not in new_page.text
    assert "テーブル情報" in new_page.text
    assert "列を追加" in new_page.text
    assert 'data-field="physical_column_name"' in new_page.text
    assert "削除案にする" in new_page.text

    proposal_json = new_page.text.split(
        '<textarea id="proposal-json" name="proposal_json" hidden>'
    )[1].split("</textarea>")[0]
    proposal_data = json.loads(html.unescape(proposal_json))
    proposal_data["columns"].append(
        {
            "physical_column_name": "product_name",
            "logical_column_name": "製品名",
            "description": "表示用の製品名。",
            "data_type": "varchar",
            "data_length": 255,
            "numeric_precision": None,
            "numeric_scale": None,
            "is_nullable": False,
            "is_primary_key": False,
            "is_unique": False,
            "is_foreign_key": False,
            "foreign_table_name": None,
            "foreign_column_name": None,
            "default_value": None,
            "input_format": None,
            "unit": None,
            "value_range": None,
            "confidentiality_level": None,
            "remarks": None,
            "sort_order": 20,
            "is_active": True,
        }
    )

    created = client.post(
        f"/tables/{table.id}/change-proposals",
        headers=headers,
        data={
            "title": "製品名列追加",
            "description": "製品名を追加する。",
            "status": "review",
            "proposal_json": json.dumps(proposal_data),
        },
        follow_redirects=False,
    )
    assert created.status_code == 303

    with SessionLocal() as db:
        proposal = db.scalar(select(ChangeProposal).where(ChangeProposal.title == "製品名列追加"))
        assert proposal is not None
        assert proposal.status == "draft"
        proposal_id = proposal.id

    detail = client.get(f"/change-proposals/{proposal_id}")
    assert detail.status_code == 200
    assert "変更内容" in detail.text
    assert "ALTER TABLE" in detail.text
    assert "ADD COLUMN" in detail.text
    assert "Alembic migrationテンプレート" in detail.text
    assert "作成中" in detail.text

    edit_page = client.get(f"/change-proposals/{proposal_id}/edit")
    assert edit_page.status_code == 200
    assert 'value="product_name"' in edit_page.text
    assert "変更案JSON" not in edit_page.text

    premature_application = client.post(
        f"/change-proposals/{proposal_id}/applications",
        headers=headers,
        data={"revision_id": "too_early", "environment": "staging"},
    )
    assert premature_application.status_code == 400
    assert "承認済みの変更案だけ" in premature_application.text

    invalid_transition = client.post(
        f"/change-proposals/{proposal_id}/status",
        headers=headers,
        data={"status": "approved"},
    )
    assert invalid_transition.status_code == 409

    review = client.post(
        f"/change-proposals/{proposal_id}/status",
        headers=headers,
        data={"status": "review", "version": 1},
        follow_redirects=False,
    )
    assert review.status_code == 303
    assert client.get(f"/change-proposals/{proposal_id}/edit").status_code == 409

    approved = client.post(
        f"/change-proposals/{proposal_id}/status",
        headers=headers,
        data={"status": "approved", "version": 2},
        follow_redirects=False,
    )
    assert approved.status_code == 303

    applied = client.post(
        f"/change-proposals/{proposal_id}/applications",
        headers=headers,
        data={"revision_id": "20260803_add_product_name", "environment": "staging", "notes": "検証適用", "version": 3},
        follow_redirects=False,
    )
    assert applied.status_code == 303

    with SessionLocal() as db:
        proposal = db.get(ChangeProposal, proposal_id)
        application = db.scalar(
            select(MigrationApplication).where(MigrationApplication.proposal_id == proposal_id)
        )
        assert proposal.status == "applied"
        assert proposal.applied_revision == "20260803_add_product_name"
        assert application.environment == "staging"

    terminal = client.post(
        f"/change-proposals/{proposal_id}/status",
        headers=headers,
        data={"status": "draft"},
    )
    assert terminal.status_code == 409


def test_readonly_cannot_create_change_proposal(client):
    headers, _ = login(client)
    table = create_table(client, headers)
    viewer_headers, _ = login(client, "viewer")
    response = client.get(f"/tables/{table.id}/change-proposals/new", headers=viewer_headers)
    assert response.status_code == 403
