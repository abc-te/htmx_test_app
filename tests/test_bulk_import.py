import pytest
from sqlalchemy import event, select, text

from app.database import SessionLocal, engine
from app.models.audit_log import AuditLog
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from conftest import login

TABLES = {
    "t_items": (
        "CREATE TABLE t_items (id INTEGER PRIMARY KEY, code VARCHAR(20) UNIQUE, dept VARCHAR(20), qty INTEGER,"
        " version INTEGER NOT NULL DEFAULT 1)",
        {"id": "bigint", "code": "varchar", "dept": "varchar", "qty": "integer"}, {"id"},
    ),
    "t_depts": (
        "CREATE TABLE t_depts (id INTEGER PRIMARY KEY, code VARCHAR(20) UNIQUE)",
        {"id": "bigint", "code": "varchar"}, {"id"},
    ),
    "t_pairs": (
        "CREATE TABLE t_pairs (a VARCHAR(5), b INTEGER, qty INTEGER, PRIMARY KEY (a, b))",
        {"a": "varchar", "b": "integer", "qty": "integer"}, {"a", "b"},
    ),
}


@pytest.fixture
def tables():
    ids = {}
    with SessionLocal() as db:
        for name, (ddl, columns, keys) in TABLES.items():
            db.execute(text(f"DROP TABLE IF EXISTS {name}"))
            db.execute(text(ddl))
            table = ManagedTable(
                schema_name="public", physical_table_name=name, logical_table_name=name, status="approved",
                is_active=True, version=1,
            )
            db.add(table)
            db.flush()
            ids[name] = table.id
            for order, (column, data_type) in enumerate(columns.items()):
                reference = name == "t_items" and column == "dept"
                db.add(
                    ManagedColumn(
                        table_id=table.id, physical_column_name=column, logical_column_name=column,
                        data_type=data_type, is_nullable=column not in keys, is_primary_key=column in keys,
                        is_foreign_key=reference, foreign_table_name="t_depts" if reference else None,
                        foreign_column_name="code" if reference else None, sort_order=order, is_active=True, version=1,
                    )
                )
        db.execute(text("INSERT INTO t_depts(code) VALUES ('D1'), ('D2')"))
        db.commit()
    yield ids
    with SessionLocal() as db:
        for name in TABLES:
            db.execute(text(f"DROP TABLE IF EXISTS {name}"))
        db.commit()


def run(sql):
    with SessionLocal() as db:
        rows = db.execute(text(sql))
        result = [tuple(row) for row in rows] if rows.returns_rows else None
        db.commit()
        return result


def items(count):
    run("INSERT INTO t_items(id, code, dept, qty) VALUES " + ", ".join(f"({i}, 'C{i}', 'D1', {i})" for i in range(1, count + 1)))


def send(client, headers, table_id, lines, dry_run=False):
    response = client.post(
        f"/api/data-editor/tables/{table_id}/import?dry_run={str(dry_run).lower()}",
        headers=headers, files={"file": ("a.csv", "\n".join(lines) + "\n", "text/csv")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_many_rows_use_few_queries(client, tables):
    headers, _ = login(client)
    items(1200)
    lines = ["id,code,dept,qty,version"]
    lines += [f"{i},C{i},D{1 + i % 2},{i * 2},1" for i in range(1, 1201)]
    lines += [f",N{i},D2,{i}," for i in range(1200)]
    counter = []
    # SQLiteでは、登録だけは1件ずつになる。
    listener = lambda *args: None if args[2].startswith("INSERT") else counter.append(args[2])
    event.listen(engine, "before_cursor_execute", listener)
    try:
        result = send(client, headers, tables["t_items"], lines)
    finally:
        event.remove(engine, "before_cursor_execute", listener)
    assert (result["applied"], result["insert_count"], result["update_count"]) == (True, 1200, 1200)
    assert len(counter) < 60
    assert run("SELECT count(*), sum(qty) FROM t_items WHERE id <= 1200") == [(1200, 1200 * 1201)]
    assert run("SELECT count(*) FROM t_items WHERE code LIKE 'N%'") == [(1200,)]
    assert run("SELECT DISTINCT version FROM t_items WHERE id <= 1200") == [(2,)]
    with SessionLocal() as db:
        logs = db.scalars(select(AuditLog).where(AuditLog.operation == "IMPORT")).all()
    assert len(logs) == 2400
    codes = dict(run("SELECT id, code FROM t_items"))
    for log in logs:
        assert codes[log.entity_id] == log.after_data["code"]
        # 登録した行と履歴が、取り違えられていない。
        assert log.entity_id == log.after_data["id"]
        if log.before_data:
            assert log.before_data["code"] == log.after_data["code"]
            assert log.after_data["qty"] == log.before_data["qty"] * 2


def test_preview_changes_nothing(client, tables):
    headers, _ = login(client)
    items(3)
    result = send(client, headers, tables["t_items"], ["id,code,qty,version", "1,C1,99,1", ",N1,1,"], True)
    assert result["errors"] == [] and not result["applied"]
    assert run("SELECT id, qty, version FROM t_items") == [(1, 1, 1), (2, 2, 1), (3, 3, 1)]
    assert run("SELECT count(*) FROM audit_logs WHERE operation = 'IMPORT'") == [(0,)]


def test_errors_are_listed_in_line_order(client, tables):
    headers, _ = login(client)
    items(4)
    result = send(client, headers, tables["t_items"], [
        "id,code,dept,qty,version",
        "999,X,D1,1,1",
        "1,C1,D9,1,1",
        "2,C2,D1,1,7",
        "3,C3,D1,abc,1",
        "4,C4,D1,1,1",
        "4,C4,D1,2,1",
    ])
    assert [item["line"] for item in result["errors"]] == [2, 3, 4, 5, 7]
    messages = [item["message"] + str(item.get("fields", "")) for item in result["errors"]]
    for message, expected in zip(
        messages,
        ["更新対象の行が見つかりません", "存在する参照先データ", "他の利用者が更新しています", "データ型", "6行目と主キーが重複"],
        strict=True,
    ):
        assert expected in message
    assert run("SELECT sum(qty) FROM t_items") == [(10,)]


@pytest.mark.parametrize("dry_run", [True, False])
def test_constraint_error_shows_the_failed_line(client, tables, dry_run):
    headers, _ = login(client)
    items(3)
    result = send(client, headers, tables["t_items"], [
        "id,code,qty,version", "1,C1,50,1", ",N1,1,", ",N2,1,", ",N1,1,", "2,C2,50,1",
    ], dry_run)
    assert not result["applied"]
    assert result["errors"] == [
        {"line": 5, "message": "一意制約または関連データの制約に違反したため、全件を取り消しました。"}
    ]
    assert run("SELECT id, qty FROM t_items") == [(1, 1), (2, 2), (3, 3)]


def test_unique_values_are_written_in_file_order(client, tables):
    headers, _ = login(client)
    items(2)
    # 空けた値を、後の行で使う。登録と更新が混ざっても順序を変えない。
    result = send(client, headers, tables["t_items"], [
        "id,code,qty,version", "1,FREE,1,1", ",C1,10,", "2,C2X,1,1", ",C2,20,",
    ])
    assert result["applied"], result
    assert run("SELECT code, qty FROM t_items ORDER BY id") == [("FREE", 1), ("C2X", 1), ("C1", 10), ("C2", 20)]


def test_composite_keys_without_version(client, tables):
    headers, _ = login(client)
    run("INSERT INTO t_pairs VALUES ('x', 1, 1), ('x', 2, 2), ('y', 1, 3)")
    exported = client.get(f"/api/data-editor/tables/{tables['t_pairs']}/export").text.lstrip("﻿")
    lines = exported.splitlines()
    assert lines[0] == "a,b,qty,version"
    changed = [lines[0]] + [",".join([p[0], p[1], str(int(p[2]) + 10), p[3]]) for p in (line.split(",") for line in lines[1:])]
    assert send(client, headers, tables["t_pairs"], changed)["applied"]
    assert run("SELECT qty FROM t_pairs ORDER BY a, b") == [(11,), (12,), (13,)]
    again = send(client, headers, tables["t_pairs"], changed)
    assert [item["line"] for item in again["errors"]] == [2, 3, 4]


def test_references_are_still_checked_per_value(client, tables):
    headers, _ = login(client)
    lines = ["code,dept,qty"] + [f"N{i},{'D1' if i % 3 else 'D9'},1" for i in range(30)] + ["Z,,1"]
    result = send(client, headers, tables["t_items"], lines)
    assert [item["line"] for item in result["errors"]] == [2 + i for i in range(0, 30, 3)]
    assert all(item["fields"] == {"dept": "存在する参照先データを選んでください。"} for item in result["errors"])
