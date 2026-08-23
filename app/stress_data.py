from __future__ import annotations

import argparse
import time
from dataclasses import dataclass

from sqlalchemy import inspect, select, text

from app.database import SessionLocal, engine
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.user import User


SCHEMA_NAME = "public"
TABLE_NAME = "ui_stress_test"
MIN_COLUMNS = 10
MAX_COLUMNS = 500
MAX_ROWS = 1_000_000


@dataclass(frozen=True)
class ColumnSpec:
    name: str
    logical_name: str
    sql_type: str
    data_type: str
    nullable: bool = True
    primary_key: bool = False
    unique: bool = False
    data_length: int | None = None


def numbered_columns(prefix: str, label: str, count: int, sql_type: str, data_type: str):
    return [
        ColumnSpec(f"{prefix}_{index:03d}", f"{label}{index:03d}", sql_type, data_type)
        for index in range(1, count + 1)
    ]


def build_columns(column_count: int) -> list[ColumnSpec]:
    if not MIN_COLUMNS <= column_count <= MAX_COLUMNS:
        raise ValueError(f"列数は{MIN_COLUMNS}～{MAX_COLUMNS}で指定してください。")

    remaining = column_count - 5
    text_count = max(1, round(remaining * 0.10))
    integer_count = max(1, round(remaining * 0.50))
    decimal_count = max(1, round(remaining * 0.20))
    flag_count = max(1, round(remaining * 0.10))
    date_count = remaining - text_count - integer_count - decimal_count - flag_count

    columns = [
        ColumnSpec("id", "ID", "BIGINT", "bigint", False, True, True),
        ColumnSpec("code", "テストコード", "VARCHAR(32)", "varchar", False, unique=True, data_length=32),
        ColumnSpec("category", "カテゴリ", "VARCHAR(20)", "varchar", False, data_length=20),
        ColumnSpec("is_active", "有効", "BOOLEAN DEFAULT TRUE", "boolean", False),
        ColumnSpec("version", "バージョン", "INTEGER DEFAULT 1", "integer", False),
    ]
    columns += numbered_columns("text", "文字列", text_count, "VARCHAR(80)", "varchar")
    columns += numbered_columns("integer", "整数", integer_count, "INTEGER", "integer")
    columns += numbered_columns("decimal", "小数", decimal_count, "NUMERIC(14,2)", "numeric")
    columns += numbered_columns("flag", "フラグ", flag_count, "BOOLEAN", "boolean")
    columns += numbered_columns("date", "日付", date_count, "DATE", "date")
    return columns


def value_expression(column: ColumnSpec, position: int) -> str:
    if column.name == "id":
        return "g"
    if column.name == "code":
        return "'ST-' || lpad(g::text, 8, '0')"
    if column.name == "category":
        return "'CAT-' || lpad(((g - 1) % 20 + 1)::text, 2, '0')"
    if column.name == "is_active":
        return "(g % 50) <> 0"
    if column.name == "version":
        return "1"
    if column.name.startswith("text_"):
        return f"'value-{position:03d}-' || lpad((g % 10000)::text, 4, '0')"
    if column.name.startswith("integer_"):
        return f"((g * {position + 3}) % 1000000)::integer"
    if column.name.startswith("decimal_"):
        return f"round((((g * {position + 7}) % 10000000)::numeric / 100), 2)"
    if column.name.startswith("flag_"):
        return f"((g + {position}) % 3) = 0"
    if column.name.startswith("date_"):
        return f"DATE '2020-01-01' + ((g + {position}) % 2190)::integer"
    raise ValueError(f"未対応の列です: {column.name}")


def quoted(name: str) -> str:
    return f'"{name}"'


def remove_existing(db) -> None:
    managed = db.scalar(
        select(ManagedTable).where(
            ManagedTable.schema_name == SCHEMA_NAME,
            ManagedTable.physical_table_name == TABLE_NAME,
        )
    )
    if managed is not None:
        db.delete(managed)
        db.flush()
    db.execute(text(f'DROP TABLE IF EXISTS {quoted(SCHEMA_NAME)}.{quoted(TABLE_NAME)}'))


def create_stress_table(row_count: int, column_count: int, replace: bool) -> None:
    if not 1 <= row_count <= MAX_ROWS:
        raise ValueError(f"行数は1～{MAX_ROWS:,}で指定してください。")
    columns = build_columns(column_count)

    with SessionLocal() as db:
        exists = inspect(engine).has_table(TABLE_NAME, schema=SCHEMA_NAME)
        registered = db.scalar(
            select(ManagedTable.id).where(
                ManagedTable.schema_name == SCHEMA_NAME,
                ManagedTable.physical_table_name == TABLE_NAME,
            )
        )
        if (exists or registered is not None) and not replace:
            raise RuntimeError("テストテーブルは既に存在します。作り直す場合は --replace を指定してください。")
        if replace:
            remove_existing(db)

        definitions = ",\n  ".join(
            f"{quoted(column.name)} {column.sql_type}{' NOT NULL' if not column.nullable else ''}"
            for column in columns
        )
        db.execute(text(f'CREATE TABLE {quoted(SCHEMA_NAME)}.{quoted(TABLE_NAME)} (\n  {definitions}\n)'))

        names = ", ".join(quoted(column.name) for column in columns)
        values = ",\n  ".join(
            value_expression(column, position) for position, column in enumerate(columns, 1)
        )
        print(f"{row_count:,}行 × {column_count}列を生成しています...", flush=True)
        started = time.monotonic()
        db.execute(text("SET LOCAL synchronous_commit = off"))
        db.execute(
            text(
                f'INSERT INTO {quoted(SCHEMA_NAME)}.{quoted(TABLE_NAME)} ({names}) '
                f'SELECT {values} FROM generate_series(1, :row_count) AS series(g)'
            ),
            {"row_count": row_count},
        )
        db.execute(
            text(
                f'ALTER TABLE {quoted(SCHEMA_NAME)}.{quoted(TABLE_NAME)} '
                f'ADD CONSTRAINT pk_{TABLE_NAME} PRIMARY KEY (id), '
                f'ADD CONSTRAINT uq_{TABLE_NAME}_code UNIQUE (code), '
                f'ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH {row_count + 1})'
            )
        )

        admin_id = db.scalar(
            select(User.id).where(User.role == "admin", User.is_active.is_(True)).order_by(User.id)
        )
        managed = ManagedTable(
            schema_name=SCHEMA_NAME,
            physical_table_name=TABLE_NAME,
            logical_table_name=f"大規模UI負荷テスト（{row_count:,}行×{column_count}列）",
            description="大量の行・列に対する一覧表示、スクロール、検索、編集の動作確認用データです。",
            purpose="Reactデータ編集画面の性能検証",
            owner_department="開発・テスト",
            source_system="PostgreSQL generate_series",
            update_frequency="必要時に再生成",
            status="approved",
            remarks=f"app.stress_dataで生成: {row_count:,}行 × {column_count}列",
            is_active=True,
            created_by=admin_id,
            updated_by=admin_id,
            version=1,
        )
        db.add(managed)
        db.flush()
        for sort_order, column in enumerate(columns, 1):
            db.add(
                ManagedColumn(
                    table_id=managed.id,
                    physical_column_name=column.name,
                    logical_column_name=column.logical_name,
                    description="UI負荷テスト用の自動生成列",
                    data_type=column.data_type,
                    data_length=column.data_length,
                    is_nullable=column.nullable,
                    is_primary_key=column.primary_key,
                    is_unique=column.unique,
                    sort_order=sort_order * 10,
                    is_active=True,
                    created_by=admin_id,
                    updated_by=admin_id,
                    version=1,
                )
            )
        db.commit()

    with engine.begin() as connection:
        connection.execute(text(f'ANALYZE {quoted(SCHEMA_NAME)}.{quoted(TABLE_NAME)}'))
    elapsed = time.monotonic() - started
    print(f"完了: {row_count:,}行 × {column_count}列（{elapsed:.1f}秒）", flush=True)


def drop_stress_table() -> None:
    with SessionLocal() as db:
        remove_existing(db)
        db.commit()
    print(f"{SCHEMA_NAME}.{TABLE_NAME} と対応メタデータを削除しました。", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Reactデータ編集画面用の大規模テストデータを生成します。")
    parser.add_argument("--rows", type=int, default=200_000)
    parser.add_argument("--columns", type=int, default=200)
    parser.add_argument("--replace", action="store_true", help="既存のテストテーブルを削除して作り直します。")
    parser.add_argument("--drop", action="store_true", help="テストテーブルとメタデータを削除します。")
    args = parser.parse_args()
    if args.drop:
        drop_stress_table()
    else:
        create_stress_table(args.rows, args.columns, args.replace)


if __name__ == "__main__":
    main()
