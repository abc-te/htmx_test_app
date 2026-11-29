import html
import json
import sys
import types

import pytest
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql

from app.database import SessionLocal
from app.models.change_proposal import ChangeProposal
from app.services.change_proposal_service import ChangeProposalService
from app.services.column_metadata_service import COLUMN_FIELDS
from app.services.migration_builder import MigrationBuilder, render_ddl, render_migration
from app.services.proposal_merge import diff_definitions
from app.services.table_metadata_service import TABLE_FIELDS
from conftest import login
from test_columns import create_column
from test_tables import create_table

TABLE = {field.name: None for field in TABLE_FIELDS} | {
    "schema_name": "public", "physical_table_name": "m_x", "is_active": True,
}


def col(name, column_id=None, **values):
    return (
        {"id": column_id}
        | {field.name: None for field in COLUMN_FIELDS}
        | {
            "physical_column_name": name, "logical_column_name": name, "data_type": "varchar", "data_length": 20,
            "column_kind": "physical", "is_nullable": True, "is_primary_key": False, "is_unique": False,
            "is_foreign_key": False,
        }
        | values
    )


def build(before, after, table=None):
    proposed = {"table": TABLE | (table or {}), "columns": after}
    diff = diff_definitions({"table": TABLE, "columns": before}, proposed)
    return MigrationBuilder(TABLE, proposed["table"], diff).build()


def run(source):
    """生成したmigrationを実行し、DBへ送られるSQLを返す。"""
    executed = []

    def execute(statement):
        compiled = text(statement).compile(dialect=postgresql.psycopg.dialect())
        assert not compiled.params
        executed.append(str(compiled).replace("%%", "%"))

    module = types.ModuleType("alembic")
    module.op = types.SimpleNamespace(execute=execute)
    original = sys.modules.get("alembic")
    sys.modules["alembic"] = module
    try:
        namespace = {}
        exec(compile(source, "migration.py", "exec"), namespace)
        namespace["upgrade"]()
    finally:
        if original is None:
            del sys.modules["alembic"]
        else:
            sys.modules["alembic"] = original
    return executed


def upgrade(before, after, table=None, title="変更"):
    return run(render_migration(build(before, after, table), 1, title))


def test_every_statement_is_executed():
    assert upgrade([col("a", 1)], [col("a", 1), col("b")]) == [
        'ALTER TABLE "public"."m_x" ADD COLUMN "b" varchar(20)'
    ]
    assert upgrade([col("a", 1)], [col("a", 1), col("b"), col("c", data_type="numeric", numeric_precision=10, numeric_scale=2)]) == [
        'ALTER TABLE "public"."m_x" ADD COLUMN "b" varchar(20)',
        'ALTER TABLE "public"."m_x" ADD COLUMN "c" numeric(10, 2)',
    ]


def test_all_changes_of_one_column_are_kept():
    executed = upgrade(
        [col("a", 1)],
        [col("a2", 1, data_length=50, is_nullable=False, default_value="未設定", is_unique=True)],
    )
    assert executed == [
        'ALTER TABLE "public"."m_x" RENAME COLUMN "a" TO "a2"',
        'ALTER TABLE "public"."m_x" ALTER COLUMN "a2" TYPE varchar(50)',
        'ALTER TABLE "public"."m_x" ALTER COLUMN "a2" SET DEFAULT \'未設定\'',
        'ALTER TABLE "public"."m_x" ALTER COLUMN "a2" SET NOT NULL',
        'ALTER TABLE "public"."m_x" ADD CONSTRAINT "uq_m_x_a2" UNIQUE ("a2")',
    ]


def test_rename_keeps_data_and_handles_swap():
    assert upgrade([col("a", 1)], [col("b", 1), col("a")]) == [
        'ALTER TABLE "public"."m_x" RENAME COLUMN "a" TO "b"',
        'ALTER TABLE "public"."m_x" ADD COLUMN "a" varchar(20)',
    ]
    swapped = upgrade([col("a", 1), col("b", 2)], [col("b", 1), col("a", 2)])
    assert swapped == [
        'ALTER TABLE "public"."m_x" RENAME COLUMN "a" TO "tmp_rename_a"',
        'ALTER TABLE "public"."m_x" RENAME COLUMN "b" TO "tmp_rename_b"',
        'ALTER TABLE "public"."m_x" RENAME COLUMN "tmp_rename_a" TO "b"',
        'ALTER TABLE "public"."m_x" RENAME COLUMN "tmp_rename_b" TO "a"',
    ]


def test_columns_without_id_are_matched_by_name():
    steps = build([col("a", 1)], [col("a", data_length=30)])
    assert [step.text for step in steps] == ['ALTER TABLE "public"."m_x" ALTER COLUMN "a" TYPE varchar(30)']


def test_table_rename_comes_first():
    assert upgrade([col("a", 1)], [col("a", 1), col("b")], {"physical_table_name": "m_y"}) == [
        'ALTER TABLE "public"."m_x" RENAME TO "m_y"',
        'ALTER TABLE "public"."m_y" ADD COLUMN "b" varchar(20)',
    ]


def test_foreign_key_is_added():
    executed = upgrade(
        [col("a", 1)],
        [col("a", 1, is_foreign_key=True, foreign_table_name="m_departments", foreign_column_name="code")],
    )
    assert executed == [
        'ALTER TABLE "public"."m_x" ADD CONSTRAINT "fk_m_x_a" FOREIGN KEY ("a") REFERENCES "public"."m_departments" ("code")'
    ]


@pytest.mark.parametrize(
    ("before", "after", "reason"),
    [
        ([col("a", 1), col("b", 2)], [col("a", 1)], "データが失われます"),
        ([col("a", 1)], [col("a", 1, is_primary_key=True)], "主キー"),
        ([col("a", 1, is_unique=True)], [col("a", 1)], "重複禁止の解除"),
        ([col("a", 1, is_foreign_key=True, foreign_table_name="t", foreign_column_name="c")], [col("a", 1)], "外部キー"),
        ([col("a", 1)], [col("a", 1, is_foreign_key=True)], "参照するテーブルと列"),
        ([col("a", 1, data_type="numeric", numeric_precision=10, numeric_scale=4)],
         [col("a", 1, data_type="numeric", numeric_precision=10, numeric_scale=2)], "丸められたり"),
        ([col("a", 1)], [col("a", 1, column_kind="calculated", calculation_formula="1")], "計算列"),
        ([col("a", 1)], [col("a", 1), col("b", data_type="varchar; DROP TABLE users")], "データ型を解釈できません"),
        ([col("a", 1), col("b", 2)], [col("b", 1)], "削除した後でないと"),
    ],
)
def test_risky_changes_stop_the_migration(before, after, reason):
    steps = build(before, after)
    with pytest.raises(NotImplementedError, match=reason):
        run(render_migration(steps, 1, "変更"))
    assert "-- 要確認: " in render_ddl(steps)
    for line in render_ddl(steps).splitlines():
        assert "DROP" not in line or line.startswith("--")


def test_metadata_and_calculated_columns_do_not_change_the_database():
    steps = build(
        [col("a", 1), col("calc", 2, column_kind="calculated")],
        [col("a", 1, logical_column_name="新しい名前"), col("calc2", column_kind="calculated")],
    )
    source = render_migration(steps, 1, "変更")
    assert run(source) == []
    assert "DBの構造変更はありません" in source


def test_text_from_users_cannot_become_sql_or_code():
    evil = "L; DROP TABLE m_x;\n DROP TABLE users; \"\"\" \\\nimport os"
    assert upgrade(
        [col("a", 1)], [col("a", 1, logical_column_name=evil, remarks=evil), col("b", description=evil)], {"remarks": evil}, evil
    ) == ['ALTER TABLE "public"."m_x" ADD COLUMN "b" varchar(20)']
    executed = upgrade([], [col("b", default_value="x'); DROP TABLE users; --")])
    assert executed == ["ALTER TABLE \"public\".\"m_x\" ADD COLUMN \"b\" varchar(20) DEFAULT 'x''); DROP TABLE users; --'"]


@pytest.mark.parametrize("value", [":name", "a::b", "10:30", ":a:b", "100%", "\\:x", "a\nb", '"""', "x;y"])
def test_default_values_are_sent_as_written(value):
    assert upgrade([], [col("b", default_value=value)]) == [
        f"ALTER TABLE \"public\".\"m_x\" ADD COLUMN \"b\" varchar(20) DEFAULT '{value}'"
    ]


@pytest.mark.parametrize(
    ("data_type", "value", "expected"),
    [
        ("varchar", "0", "'0'"), ("integer", "0", "0"), ("boolean", "true", "true"), ("varchar", "'x'", "'x'"),
        ("timestamptz", "now()", "now()"), ("date", "2026-01-01", "'2026-01-01'"),
    ],
)
def test_default_expressions(data_type, value, expected):
    statement = upgrade([], [col("b", data_type=data_type, data_length=None, default_value=value)])[0]
    assert statement.endswith(f"DEFAULT {expected}")


def test_text_is_converted_with_cast_and_length_is_not_truncated():
    assert upgrade([col("a", 1)], [col("a", 1, data_type="integer", data_length=None, default_value="0")]) == [
        'ALTER TABLE "public"."m_x" ALTER COLUMN "a" TYPE integer USING CAST("a" AS integer)',
        'ALTER TABLE "public"."m_x" ALTER COLUMN "a" SET DEFAULT 0',
    ]
    # USING CAST を付けると、長い値がエラーにならずに切り捨てられる。
    assert upgrade([col("a", 1)], [col("a", 1, data_length=5)]) == [
        'ALTER TABLE "public"."m_x" ALTER COLUMN "a" TYPE varchar(5)'
    ]


def test_long_constraint_names_fit_postgresql():
    name = "長い列名" * 10
    statement = upgrade([col(name, 1)], [col(name, 1, is_unique=True)])[0]
    constraint = statement.split('ADD CONSTRAINT "')[1].split('"')[0]
    assert len(constraint.encode()) <= 63


def proposal_data_of(page):
    raw = page.text.split('<textarea id="proposal-json" name="proposal_json" hidden>')[1].split("</textarea>")[0]
    return json.loads(html.unescape(raw))


def test_rename_through_the_screen_keeps_the_same_column(client):
    headers, _ = login(client)
    table = create_table(client, headers)
    column = create_column(client, headers, table.id)
    page = client.get(f"/tables/{table.id}/change-proposals/new")
    assert f'data-column-id="{column.id}"' in page.text
    data = proposal_data_of(page)
    assert data["columns"][0]["id"] == column.id
    data["columns"][0]["physical_column_name"] = "item_code"
    created = client.post(
        f"/tables/{table.id}/change-proposals",
        headers=headers,
        data={"title": "改名", "proposal_json": json.dumps(data)},
    )
    assert "product_code → item_code（列名の変更）" in created.text
    assert "RENAME COLUMN" in created.text
    assert "削除候補列" not in created.text

    with SessionLocal() as db:
        proposal = db.scalar(select(ChangeProposal).where(ChangeProposal.title == "改名"))
        proposal_id = proposal.id
        assert len(run(ChangeProposalService(db).alembic_template(proposal))) == 1
    assert proposal_data_of(client.get(f"/change-proposals/{proposal_id}/edit"))["columns"][0]["id"] == column.id


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda columns: columns.append(dict(columns[0], id=None)), "DBの列名が重複"),
        (lambda columns: columns.append(dict(columns[0], physical_column_name="other")), "列の情報が正しくありません"),
        (lambda columns: columns[0].update(id=999999), "列の情報が正しくありません"),
        (lambda columns: columns[0].update(physical_column_name=" "), "DBの列名が空欄"),
        (lambda columns: columns.append("x"), "DBの列名が空欄"),
    ],
)
def test_invalid_columns_are_rejected(client, change, message):
    headers, _ = login(client)
    table = create_table(client, headers)
    create_column(client, headers, table.id)
    data = proposal_data_of(client.get(f"/tables/{table.id}/change-proposals/new"))
    change(data["columns"])
    response = client.post(
        f"/tables/{table.id}/change-proposals", headers=headers, data={"title": "x", "proposal_json": json.dumps(data)}
    )
    assert response.status_code == 400
    assert message in response.text


def test_unchanged_proposal_has_no_difference(client):
    headers, _ = login(client)
    table = create_table(client, headers)
    create_column(client, headers, table.id)
    data = proposal_data_of(client.get(f"/tables/{table.id}/change-proposals/new"))
    data["columns"][0]["data_length"] = "20); DROP TABLE users; --"
    response = client.post(
        f"/tables/{table.id}/change-proposals", headers=headers, data={"title": "x", "proposal_json": json.dumps(data)}
    )
    assert "比較元の定義との違いはありません" in response.text
    assert "DROP TABLE" not in response.text
