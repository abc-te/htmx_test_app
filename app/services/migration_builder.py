"""変更案から、DDLプレビューとAlembic migrationを組み立てる。

安全に自動化できる文だけを実行対象（STATEMENT）にする。データを失う変更や、実DBの状態を見ないと
書けない変更は要確認（MANUAL）とし、開発者が対応するまでmigrationを失敗させる。
利用者の入力は、引用・検証した上で文に入れ、コメントには1行にして入れる。
"""

import hashlib
import re
from dataclasses import dataclass
from typing import Any

STATEMENT = "statement"
MANUAL = "manual"
NOTE = "note"

CHAR_TYPES = {"varchar", "character varying", "char", "character", "bpchar"}
TEXT_TYPES = CHAR_TYPES | {"text"}
DECIMAL_TYPES = {"numeric", "decimal"}
INTEGER_SIZES = {"smallint": 1, "int2": 1, "integer": 2, "int": 2, "int4": 2, "bigint": 3, "int8": 3}
TYPE_ALIASES = {
    "character varying": "varchar", "character": "char", "bpchar": "char", "decimal": "numeric",
    "int": "integer", "int4": "integer", "int8": "bigint", "int2": "smallint", "bool": "boolean",
    "timestamp without time zone": "timestamp", "timestamp with time zone": "timestamptz",
}
TYPE_PATTERN = re.compile(
    r"([a-z][a-z0-9_]*(?: [a-z][a-z0-9_]*)*)(?:\s*\(\s*(\d{1,5})\s*(?:,\s*(\d{1,4})\s*)?\))?", re.IGNORECASE
)
DEFAULT_EXPRESSION = re.compile(
    r"-?\d+(?:\.\d+)?|true|false|null|now\(\)|current_timestamp|current_date|gen_random_uuid\(\)", re.IGNORECASE
)
QUOTED_LITERAL = re.compile(r"'(?:[^']|'')*'")
MAX_IDENTIFIER_BYTES = 63
# 変えるとDBの構造に影響する、列の項目。
STRUCTURAL_FIELDS = {
    "physical_column_name", "column_kind", "data_type", "data_length", "numeric_precision", "numeric_scale",
    "is_nullable", "default_value", "is_primary_key", "is_unique", "is_foreign_key", "foreign_table_name",
    "foreign_column_name",
}


@dataclass(frozen=True)
class Step:
    kind: str
    text: str
    reason: str = ""


class UnsafeDefinition(ValueError):
    """そのままではSQLにできない定義。"""


@dataclass(frozen=True)
class SqlType:
    name: str
    length: int | None = None
    precision: int | None = None
    scale: int | None = None

    def __str__(self) -> str:
        if self.length is not None:
            return f"{self.name}({self.length})"
        if self.precision is not None:
            return f"{self.name}({self.precision})" if self.scale is None else f"{self.name}({self.precision}, {self.scale})"
        return self.name


def quote_identifier(value: Any) -> str:
    return '"' + str(value).replace('"', '""') + '"'


def sql_literal(value: Any) -> str:
    return "NULL" if value is None else "'" + str(value).replace("'", "''") + "'"


def one_line(value: Any) -> str:
    """コメントに入れる文字列。改行でコメントの外へ出ないようにする。"""
    text = "".join(char if char.isprintable() else " " for char in str(value))
    return " ".join(text.split())


def parse_type(column: dict[str, Any]) -> SqlType:
    raw = " ".join(str(column.get("data_type") or "").split())
    match = TYPE_PATTERN.fullmatch(raw)
    if not match:
        raise UnsafeDefinition(f"データ型を解釈できません: {one_line(raw) or '（空欄）'}")
    name = match.group(1).lower()
    name = TYPE_ALIASES.get(name, name)
    first = int(match.group(2)) if match.group(2) else None
    second = int(match.group(3)) if match.group(3) else None
    if name in CHAR_TYPES:
        length = first if first is not None else column.get("data_length")
        return SqlType(name, length=length or None)
    if name in DECIMAL_TYPES:
        if first is not None:
            return SqlType(name, precision=first, scale=second)
        precision = column.get("numeric_precision")
        return SqlType(name, precision=precision, scale=column.get("numeric_scale")) if precision else SqlType(name)
    if first is not None:
        return SqlType(name, precision=first, scale=second)
    return SqlType(name)


def default_sql(value: str, type_name: str) -> str:
    """初期値。文字列の列では、nullや数字も文字として扱う。"""
    text = str(value).strip()
    if QUOTED_LITERAL.fullmatch(text):
        return text
    if type_name not in TEXT_TYPES and DEFAULT_EXPRESSION.fullmatch(text):
        return text
    return sql_literal(text)


def constraint_name(prefix: str, *parts: str) -> str:
    name = "_".join((prefix, *parts))
    if len(name.encode()) <= MAX_IDENTIFIER_BYTES:
        return name
    digest = hashlib.sha256(name.encode()).hexdigest()[:8]
    return name.encode()[: MAX_IDENTIFIER_BYTES - 9].decode(errors="ignore") + "_" + digest


def is_physical(column: dict[str, Any]) -> bool:
    return column.get("column_kind") != "calculated"


def reference_of(column: dict[str, Any]) -> tuple[str, str] | None:
    if not column.get("is_foreign_key"):
        return None
    return column.get("foreign_table_name") or "", column.get("foreign_column_name") or ""


class MigrationBuilder:
    def __init__(self, current_table: dict[str, Any], proposed_table: dict[str, Any], diff: dict[str, list]):
        self.schema = current_table["schema_name"]
        self.old_name = current_table["physical_table_name"]
        self.name = proposed_table.get("physical_table_name") or self.old_name
        self.diff = diff
        self.steps: list[Step] = []

    @property
    def qualified(self) -> str:
        return f"{quote_identifier(self.schema)}.{quote_identifier(self.name)}"

    def build(self) -> list[Step]:
        self._table()
        self._renames()
        for column in self.diff["removed_columns"]:
            self._remove(column)
        for item in self.diff["changed_columns"]:
            self._change(item["before"], item["after"], {change["field"] for change in item["changes"]})
        for column in self.diff["added_columns"]:
            self._add(column)
        return self.steps

    def _statement(self, text: str) -> None:
        self.steps.append(Step(STATEMENT, text))

    def _manual(self, reason: str, text: str = "") -> None:
        self.steps.append(Step(MANUAL, text, one_line(reason)))

    def _note(self, reason: str) -> None:
        self.steps.append(Step(NOTE, "", one_line(reason)))

    def _alter(self, action: str) -> str:
        return f"ALTER TABLE {self.qualified} {action}"

    def _alter_column(self, name: str, action: str) -> str:
        return self._alter(f"ALTER COLUMN {quote_identifier(name)} {action}")

    def _table(self) -> None:
        metadata = []
        for change in self.diff["table_changes"]:
            if change["field"] == "physical_table_name":
                old = f"{quote_identifier(self.schema)}.{quote_identifier(self.old_name)}"
                self._statement(f"ALTER TABLE {old} RENAME TO {quote_identifier(self.name)}")
            elif change["field"] == "schema_name":
                self._manual(
                    f"スキーマの変更（{change['before']} → {change['after']}）は、権限を確認して手作業で行ってください。"
                )
            else:
                metadata.append(change["field"])
        if metadata:
            self._note("テーブルの定義だけの変更（DBは変わりません）: " + ", ".join(metadata))

    def _renames(self) -> None:
        """列名の変更。入れ替えや玉突きでも衝突しないように、必要なら仮の名前を経由する。"""
        pairs = [
            (item["before"]["physical_column_name"], item["after"]["physical_column_name"])
            for item in self.diff["changed_columns"]
            if is_physical(item["before"])
            and is_physical(item["after"])
            and item["before"]["physical_column_name"] != item["after"]["physical_column_name"]
        ]
        old_names = {old for old, _ in pairs}
        remaining = {item["physical_column_name"] for item in self.diff["removed_columns"] if is_physical(item)}
        remaining |= {
            item["before"]["physical_column_name"]
            for item in self.diff["changed_columns"]
            if is_physical(item["before"]) and not is_physical(item["after"])
        }
        later = []
        for old, new in pairs:
            action = f"RENAME COLUMN {quote_identifier(old)} TO {quote_identifier(new)}"
            if new in remaining:
                self._manual(f"列 {new} を削除した後でないと、{old} から {new} へ名前を変えられません。", self._alter(action))
            elif new in old_names:
                temporary = constraint_name("tmp_rename", old)
                self._statement(self._alter(f"RENAME COLUMN {quote_identifier(old)} TO {quote_identifier(temporary)}"))
                later.append(self._alter(f"RENAME COLUMN {quote_identifier(temporary)} TO {quote_identifier(new)}"))
            else:
                later.append(self._alter(action))
        for statement in later:
            self._statement(statement)

    def _remove(self, column: dict[str, Any]) -> None:
        name = column["physical_column_name"]
        if not is_physical(column):
            self._note(f"計算列 {name} の削除（DBは変わりません）")
            return
        self._manual(
            f"列 {name} の削除でデータが失われます。使われていないことを確認してください。",
            self._alter(f"DROP COLUMN {quote_identifier(name)}"),
        )

    def _add(self, column: dict[str, Any]) -> None:
        name = column["physical_column_name"]
        if not is_physical(column):
            self._note(f"計算列 {name} の追加（DBは変わりません）")
            return
        try:
            sql_type = parse_type(column)
        except UnsafeDefinition as exc:
            self._manual(f"列 {name} を追加できません。{exc}")
            return
        parts = [quote_identifier(name), str(sql_type)]
        default = column.get("default_value")
        if default not in (None, ""):
            parts.append("DEFAULT " + default_sql(default, sql_type.name))
        if not column.get("is_nullable"):
            parts.append("NOT NULL")
            if default in (None, ""):
                self._note(
                    f"列 {name} は必須で初期値がありません。行があると失敗するため、"
                    "空欄可で追加し、値を入れてから必須にしてください。"
                )
        self._statement(self._alter("ADD COLUMN " + " ".join(parts)))
        self._constraints({}, column)

    def _change(self, before: dict[str, Any], after: dict[str, Any], fields: set[str]) -> None:
        name = after["physical_column_name"]
        if not is_physical(before) and not is_physical(after):
            self._note(f"計算列 {name} の変更（DBは変わりません）")
            return
        if not is_physical(before):
            self._note(f"列 {name} を計算列から通常列にするため、DBに列を追加します。")
            self._add(after)
            return
        if not is_physical(after):
            self._manual(
                f"列 {before['physical_column_name']} を計算列にすると、DBの列は不要になります。削除するとデータが失われます。",
                self._alter(f"DROP COLUMN {quote_identifier(before['physical_column_name'])}"),
            )
            return

        before_default = before.get("default_value") or None
        after_default = after.get("default_value") or None
        if before_default is not None and before_default != after_default:
            # 今の初期値が新しい型に変換できないことがあるため、型を変える前に外す。
            self._statement(self._alter_column(name, "DROP DEFAULT"))
        new_type = self._type_change(name, before, after)
        if after_default is not None and before_default != after_default:
            if new_type is None:
                self._manual(f"列 {name} の初期値を決められません。データ型を確認してください。")
            else:
                self._statement(self._alter_column(name, "SET DEFAULT " + default_sql(after_default, new_type.name)))
        if bool(before.get("is_nullable")) != bool(after.get("is_nullable")):
            if after.get("is_nullable"):
                self._statement(self._alter_column(name, "DROP NOT NULL"))
            else:
                self._note(f"列 {name} に空欄の行があると失敗します。先に値を入れてください。")
                self._statement(self._alter_column(name, "SET NOT NULL"))
        self._constraints(before, after)

        metadata = sorted(fields - STRUCTURAL_FIELDS)
        if metadata:
            self._note(f"列 {name} の定義だけの変更（DBは変わりません）: " + ", ".join(metadata))

    def _type_change(self, name: str, before: dict[str, Any], after: dict[str, Any]) -> SqlType | None:
        """変更後の型を返す。解釈できない場合は要確認にして None を返す。"""
        definition = ("data_type", "data_length", "numeric_precision", "numeric_scale")
        changed = any(before.get(field) != after.get(field) for field in definition)
        try:
            new = parse_type(after)
        except UnsafeDefinition as exc:
            if changed:
                self._manual(f"列 {name} の型を変更できません。{exc}")
            return None
        if not changed:
            return new
        try:
            old = parse_type(before)
        except UnsafeDefinition as exc:
            self._manual(
                f"列 {name} の今の型を確認してください。{exc}", self._alter_column(name, f"TYPE {new}")
            )
            return new
        if old == new:
            return new
        action = f"TYPE {new}"
        if old.name in TEXT_TYPES and new.name not in TEXT_TYPES:
            action += f" USING CAST({quote_identifier(name)} AS {new})"
        statement = self._alter_column(name, action)
        if loses_data(old, new):
            self._manual(
                f"列 {name} の型を {old} から {new} に変えると、値が丸められたり失われたりします。既存の値を確認してください。",
                statement,
            )
        else:
            self._statement(statement)
        return new

    def _constraints(self, before: dict[str, Any], after: dict[str, Any]) -> None:
        name = after["physical_column_name"]
        column = quote_identifier(name)
        if bool(before.get("is_primary_key")) != bool(after.get("is_primary_key")):
            self._manual(f"列 {name} の主キーの変更は、今の主キー制約を確認して手作業で行ってください。")
        if bool(before.get("is_unique")) != bool(after.get("is_unique")):
            if not after.get("is_unique"):
                self._manual(f"列 {name} の重複禁止の解除は、実際の制約名を確認して手作業で行ってください。")
            elif not after.get("is_primary_key"):
                key = quote_identifier(constraint_name("uq", self.name, name))
                self._statement(self._alter(f"ADD CONSTRAINT {key} UNIQUE ({column})"))
        old_reference, new_reference = reference_of(before), reference_of(after)
        if old_reference == new_reference:
            return
        if old_reference:
            self._manual(f"列 {name} の今の参照（外部キー）は、実際の制約名を確認して手作業で外してください。")
        if not new_reference:
            return
        schema, _, target = new_reference[0].rpartition(".")
        if not target or not new_reference[1]:
            self._manual(f"列 {name} の参照するテーブルと列が決まっていません。")
            return
        key = quote_identifier(constraint_name("fk", self.name, name))
        self._statement(
            self._alter(
                f"ADD CONSTRAINT {key} FOREIGN KEY ({column}) REFERENCES "
                f"{quote_identifier(schema or self.schema)}.{quote_identifier(target)} ({quote_identifier(new_reference[1])})"
            )
        )


def loses_data(old: SqlType, new: SqlType) -> bool:
    """エラーにならずに、値が丸められる・失われる可能性がある型の変更。"""
    if old.name in TEXT_TYPES:
        # 文字数を減らす変更は、収まらない値があるとDBがエラーにする。
        if new.name == "char" or new.name not in TEXT_TYPES:
            return (new.name in DECIMAL_TYPES and new.precision is not None) or new.name in {"date", "time", "char"}
        return False
    if new.name in TEXT_TYPES:
        return False
    if old.name in INTEGER_SIZES:
        # 桁あふれはDBがエラーにする。
        return new.name not in INTEGER_SIZES and new.name not in DECIMAL_TYPES
    if old.name in DECIMAL_TYPES and new.name in DECIMAL_TYPES:
        if new.precision is None:
            return False
        if old.precision is None:
            return True
        return (new.scale or 0) < (old.scale or 0)
    if old.name == "date" and new.name in {"timestamp", "timestamptz"}:
        return False
    return old.name != new.name or (new.precision is not None and new.precision != old.precision)


def escape_bind_parameters(statement: str) -> str:
    """op.execute の文字列では、:name がバインド変数とみなされるため、コロンをすべて打ち消す。"""
    return statement.replace(":", "\\:")


def render_ddl(steps: list[Step]) -> str:
    lines = ["-- 変更案から作成したDDLです。実行前に内容を確認してください。"]
    if not any(step.kind != NOTE for step in steps):
        lines.append("-- DBの構造変更はありません。")
    for step in steps:
        if step.kind == STATEMENT:
            # 初期値などに改行が含まれても、そのまま1つの文として表示する。
            lines.append(f"{step.text};")
        elif step.kind == MANUAL:
            lines.append(f"-- 要確認: {step.reason}")
            if step.text:
                lines.append(f"--   {one_line(step.text)};")
        else:
            lines.append(f"-- {step.reason}")
    return "\n".join(lines) + "\n"


def render_migration(steps: list[Step], proposal_id: int, title: str) -> str:
    heading = one_line(title).replace("\\", "/").replace('"', "'")
    body = [f"    # 変更案 {proposal_id}: {heading}", "    # 実行前に、すべての文を確認してください。"]
    has_code = False
    for step in steps:
        if step.kind == STATEMENT:
            body.append(f"    op.execute({escape_bind_parameters(step.text)!r})")
            has_code = True
        elif step.kind == MANUAL:
            body.append(f"    # 要確認: {step.reason}")
            if step.text:
                body.append(f"    # op.execute({escape_bind_parameters(step.text)!r})")
            body.append(f"    raise NotImplementedError({'要確認: ' + step.reason!r})  # 対応したらこの行を消す")
            has_code = True
        else:
            body.append(f"    # {step.reason}")
    if not has_code:
        body.append("    # DBの構造変更はありません。")
        body.append("    pass")
    upgrade = "\n".join(body)
    downgrade = (
        '    raise NotImplementedError("戻す処理は手作業で書いてください。")' if has_code else "    pass"
    )
    return f'''"""変更案 {proposal_id}: {heading}

Revision ID: <fill_revision_id>
Revises: <fill_down_revision>
Create Date: <fill_create_date>
"""

from alembic import op


revision = "<fill_revision_id>"
down_revision = "<fill_down_revision>"
branch_labels = None
depends_on = None


def upgrade() -> None:
{upgrade}


def downgrade() -> None:
{downgrade}
'''
