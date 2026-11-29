from __future__ import annotations

import csv
import io
import json
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any
from urllib.parse import quote

from fastapi import HTTPException
from sqlalchemy import (
    Boolean, Date, DateTime, Integer, Numeric, String, UniqueConstraint, Uuid, and_, case, cast, extract, func, or_, select,
)
from sqlalchemy.orm import Session

from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.trend_view import TrendView
from app.models.user import User
from app.services.audit_service import AuditService, serialize_row
from app.services.data_editor_rules import resolve_managed_table
from app.services.data_editor_service import DataEditorService
from app.services.input_rule_service import _is_unique, _type_family
from app.services.metadata_base import LOCK_ERROR, FieldSpec

MAX_ROW_COLUMNS = 4
MAX_MONTHS = 36
DEFAULT_MONTHS = 12
PAGE_SIZE = 50
MAX_EXPORT_ROWS = 5000
KEY_CHUNK_SIZE = 200
ROW_TYPES = (String, Integer, Numeric, Date, DateTime, Uuid, Boolean)
STATE_LABELS = {"empty": "未入力", "invalid": "計算できない"}
TREND_FIELDS = [
    FieldSpec("name", "名前", required=True, max_length=255),
    FieldSpec("description", "説明", type="textarea"),
    FieldSpec("month_column", "年月の列", required=True),
    FieldSpec("row_columns", "行にする列", required=True),
    FieldSpec("numerator_column", "分子の列", required=True),
    FieldSpec("denominator_column", "分母の列", required=True),
    FieldSpec("standard_reference", "標準を探すための列"),
    FieldSpec("standard_table", "標準のテーブル"),
    FieldSpec("standard_key", "標準のテーブルで探す列"),
    FieldSpec("standard_result", "標準の値の列"),
    FieldSpec("standard_from", "適用開始日の列"),
    FieldSpec("standard_to", "適用終了日の列"),
    FieldSpec("digits", "小数の桁数", type="number"),
    FieldSpec("warning_pct", "注意にする差異率(%)"),
    FieldSpec("alert_pct", "警告にする差異率(%)"),
]
STANDARD_FIELDS = ("standard_reference", "standard_table", "standard_key", "standard_result")
PERIOD_FIELDS = ("standard_from", "standard_to")


class TrendError(ValueError):
    """設定した列などが、今のテーブルに合わない。"""


@dataclass
class Cell:
    """1つの月の値。recordsは行数、completeは分子と分母がそろった行数。"""

    records: int = 0
    complete: int = 0
    value: Decimal | None = None
    difference: Decimal | None = None
    level: str = ""
    standard: Decimal | None = None
    # 標準が前の月から変わったか、月の途中で変わったか。
    revised: bool = False
    partial: bool = False

    @property
    def state(self) -> str:
        if not self.records:
            return "empty"
        return "value" if self.value is not None else "invalid"


@dataclass
class Row:
    key: tuple
    labels: list[str]
    standard: Decimal | None = None
    cells: list[Cell] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    chart: dict[str, Any] = field(default_factory=dict)


def parse_month(value: str | None) -> date | None:
    try:
        month = datetime.strptime(value or "", "%Y-%m").date()
    except ValueError:
        return None
    return month if 1900 <= month.year < 9999 else None


def rounded(value: Decimal, digits: int) -> Decimal:
    with localcontext() as context:
        context.prec = 100
        return value.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)


def shift(month: date, count: int) -> date:
    index = month.year * 12 + month.month - 1 + count
    return date(index // 12, index % 12 + 1, 1)


def month_count(start: date, end: date) -> int:
    return (end.year - start.year) * 12 + end.month - start.month + 1


@dataclass(frozen=True)
class Revision:
    """標準の1つの版。開始日と終了日は、どちらもその日を含む。"""

    start: date
    end: date | None
    value: Decimal | None


def standard_at(revisions: list[Revision], month: date) -> tuple[Decimal | None, bool]:
    """（その月と比べる標準, 月の途中で変わるか）。

    月初に有効な版を使う。なければ、その月の途中から始まる最初の版を使う。
    """
    last = month_end(month)
    current = max(
        (row for row in revisions if row.start <= month and (row.end is None or row.end >= month)),
        key=lambda row: row.start, default=None,
    )
    started = sorted((row for row in revisions if month < row.start <= last), key=lambda row: row.start)
    partial = bool(started) or (current is not None and current.end is not None and current.end < last)
    chosen = current or (started[0] if started else None)
    return (chosen.value if chosen else None), partial


def month_end(month: date) -> date:
    return month.replace(day=monthrange(month.year, month.month)[1])


def to_date(value) -> date | None:
    return value.date() if isinstance(value, datetime) else value


def to_decimal(value) -> Decimal | None:
    if value is None:
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def _is_unique_pair(table, names: set[str]) -> bool:
    if {column.name for column in table.primary_key.columns} == names:
        return True
    unique = [index for index in table.indexes if index.unique]
    unique += [item for item in table.constraints if isinstance(item, UniqueConstraint)]
    return any({column.name for column in item.columns} == names for item in unique)


class TrendService:
    def __init__(self, db: Session):
        self.db = db
        self.editor = DataEditorService(db)
        self.audit = AuditService(db)

    # --- 設定 -----------------------------------------------------------------

    @staticmethod
    def ensure_admin(user: User) -> None:
        if user.role != "admin":
            raise PermissionError("権限がありません。")

    def get(self, view_id: int) -> TrendView | None:
        return self.db.get(TrendView, view_id)

    def list(self, user: User, include_inactive: bool = False) -> list[TrendView]:
        """見られる推移。使う列を1つでも見られなければ含めない。"""
        stmt = select(TrendView).order_by(TrendView.name, TrendView.id)
        if not (include_inactive and user.role == "admin"):
            stmt = stmt.where(TrendView.is_active.is_(True))
        return [view for view in self.db.scalars(stmt) if self.can_view(user, view)]

    def can_view(self, user: User, view: TrendView) -> bool:
        managed = self.db.get(ManagedTable, view.table_id)
        if managed is None or not managed.is_active or not (view.is_active or user.role == "admin"):
            return False
        names = (view.month_column, view.numerator_column, view.denominator_column, *view.row_columns)
        return self.editor._can_read(user, managed, *names)

    def normalize(self, form: dict[str, Any], row_columns: list[str]) -> dict[str, Any]:
        def text(name):
            return str(form.get(name) or "").strip() or None

        data: dict[str, Any] = {item.name: text(item.name) for item in TREND_FIELDS if item.type != "number"}
        data["row_columns"] = list(dict.fromkeys(name for name in row_columns if name))
        for name, default in (("digits", "4"), ("warning_pct", "10"), ("alert_pct", "20")):
            data[name] = text(name) or default
        if not data["standard_reference"]:
            data.update(dict.fromkeys(STANDARD_FIELDS + PERIOD_FIELDS))
        return data

    def validate(self, table_id: int, data: dict[str, Any]) -> dict[str, str]:
        errors: dict[str, str] = {}
        for item in TREND_FIELDS:
            if item.required and not data.get(item.name):
                errors[item.name] = "必須項目です。"
            elif item.max_length and len(str(data.get(item.name) or "")) > item.max_length:
                errors[item.name] = f"{item.max_length}文字以内で入力してください。"
        try:
            data["digits"] = int(data["digits"])
            if not 0 <= data["digits"] <= 10:
                raise ValueError
        except ValueError:
            errors["digits"] = "0から10の整数で入力してください。"
        for name in ("warning_pct", "alert_pct"):
            try:
                data[name] = Decimal(str(data[name]))
                if not data[name].is_finite() or not 0 < data[name] <= 1000:
                    raise ValueError
            except (ValueError, ArithmeticError):
                errors[name] = "0より大きく1000以下の数で入力してください。"
        if "warning_pct" not in errors and "alert_pct" not in errors and data["warning_pct"] > data["alert_pct"]:
            errors["alert_pct"] = "注意の差異率以上にしてください。"
        if len(data["row_columns"]) > MAX_ROW_COLUMNS:
            errors["row_columns"] = f"{MAX_ROW_COLUMNS}列までです。"
        managed = self.db.get(ManagedTable, table_id)
        if managed is None or not managed.is_active:
            return errors | {"_global": "対象テーブルを選んでください。"}
        table = self.editor._physical_table(managed)
        columns = self._columns(managed, table)

        def check(name: str, kinds: tuple, message: str) -> None:
            value = data.get(name)
            if value and name not in errors and (value not in columns or not isinstance(table.c[value].type, kinds)):
                errors[name] = message

        check("month_column", (Date, DateTime), "日付の列から選んでください。")
        check("numerator_column", (Numeric, Integer), "数値の列から選んでください。")
        check("denominator_column", (Numeric, Integer), "数値の列から選んでください。")
        if any(name not in columns for name in data["row_columns"]):
            errors["row_columns"] = "このテーブルの列から選んでください。"
        elif any(not isinstance(table.c[name].type, ROW_TYPES) for name in data["row_columns"]):
            errors["row_columns"] = "文字、数値、日付などの列から選んでください。"
        elif {data["month_column"], data["numerator_column"], data["denominator_column"]} & set(data["row_columns"]):
            errors["row_columns"] = "年月、分子、分母とは別の列を選んでください。"
        if data["standard_reference"] and not errors.keys() & {"row_columns"}:
            errors.update(self._standard_errors(managed, table, data))
        return errors

    def _standard_errors(self, managed, table, data) -> dict[str, str]:
        if data["standard_reference"] not in data["row_columns"]:
            return {"standard_reference": "行にする列の中から選んでください。"}
        missing = {name: "標準と比べる場合は必須です。" for name in STANDARD_FIELDS if not data[name]}
        if missing:
            return missing
        target = resolve_managed_table(self.db, data["standard_table"], managed.schema_name)
        if target is None:
            return {"standard_table": "管理対象のテーブルから選んでください。"}
        target_table = self.editor._physical_table(target)
        columns = self._columns(target, target_table)
        if data["standard_key"] not in columns:
            return {"standard_key": "標準のテーブルの列から選んでください。"}
        errors = self._period_errors(target_table, columns, data)
        if errors:
            return errors
        if _type_family(target_table.c[data["standard_key"]]) != _type_family(table.c[data["standard_reference"]]):
            return {"standard_key": "探すための列と同じ種類の列を選んでください。"}
        result = data["standard_result"]
        if result not in columns or not isinstance(target_table.c[result].type, (Numeric, Integer)):
            return {"standard_result": "数値の列から選んでください。"}
        return {}

    @staticmethod
    def _period_errors(table, columns, data) -> dict[str, str]:
        """1つの月の標準が1行に決まることを確かめる。"""
        start, end, key = data["standard_from"], data["standard_to"], data["standard_key"]
        if start is None:
            if end is not None:
                return {"standard_from": "適用終了日の列を選ぶ場合は必須です。"}
            if not _is_unique(table, key):
                return {"standard_key": "重複しない列を選ぶか、適用開始日の列を選んでください。"}
            return {}
        for name, value in (("standard_from", start), ("standard_to", end)):
            if value is not None and (value not in columns or not isinstance(table.c[value].type, (Date, DateTime))):
                return {name: "日付の列から選んでください。"}
        if start == end:
            return {"standard_to": "適用開始日とは別の列を選んでください。"}
        if not _is_unique(table, key) and not _is_unique_pair(table, {key, start}):
            return {"standard_from": "探す列と適用開始日の組み合わせに、一意制約がありません。"}
        return {}

    @staticmethod
    def _columns(managed: ManagedTable, table) -> dict[str, ManagedColumn]:
        return {
            column.physical_column_name: column
            for column in managed.columns
            if column.is_active and column.column_kind != "calculated" and column.physical_column_name in table.c
        }

    def save(self, user: User, view: TrendView | None, table_id: int, form: dict[str, Any], row_columns: list[str]):
        self.ensure_admin(user)
        data = self.normalize(form, row_columns)
        errors = self.validate(table_id, data)
        if view is not None and str(form.get("version")) != str(view.version):
            errors["_global"] = LOCK_ERROR
        if errors:
            return None, errors
        before = serialize_audit(view) if view is not None else None
        if view is None:
            view = TrendView(table_id=table_id, is_active=True, created_by=user.id, version=1)
            self.db.add(view)
        else:
            view.version += 1
        for name, value in data.items():
            if name not in PERIOD_FIELDS:
                setattr(view, name, value)
        view.set_period(data["standard_from"], data["standard_to"])
        view.updated_by = user.id
        self.db.flush()
        self.audit.record(
            "trend_view", view.id, "UPDATE" if before else "INSERT", before, serialize_audit(view), user.id
        )
        self.db.commit()
        return view, {}

    def set_active(self, user: User, view: TrendView, active: bool, version: str) -> str | None:
        self.ensure_admin(user)
        if version != str(view.version):
            return LOCK_ERROR
        before = serialize_audit(view)
        view.is_active, view.updated_by = active, user.id
        view.version += 1
        self.db.flush()
        self.audit.record(
            "trend_view", view.id, "RESTORE" if active else "DISABLE", before, serialize_audit(view), user.id
        )
        self.db.commit()
        return None

    def form_options(self, table_id: int | None) -> dict[str, Any]:
        tables = [
            row for row in self.db.scalars(
                select(ManagedTable).where(ManagedTable.is_active.is_(True)).order_by(ManagedTable.logical_table_name)
            )
        ]
        options: dict[str, Any] = {"tables": tables, "columns": [], "standard_tables": []}
        managed = next((row for row in tables if row.id == table_id), None)
        if managed is None:
            return options
        options["columns"] = self._column_options(managed)
        for row in tables:
            if row.schema_name != managed.schema_name:
                continue
            columns = self._column_options(row)
            if any(item["family"] == "number" for item in columns):
                options["standard_tables"].append(
                    {"name": row.physical_table_name, "label": row.logical_table_name, "columns": columns}
                )
        return options

    def _column_options(self, managed: ManagedTable) -> list[dict[str, Any]]:
        try:
            table = self.editor._physical_table(managed)
        except HTTPException:
            return []
        result = []
        for name, column in self._columns(managed, table).items():
            kind = table.c[name].type
            family = "month" if isinstance(kind, (Date, DateTime)) else "number" if isinstance(kind, (Numeric, Integer)) else "text"
            result.append(
                {
                    "name": name, "label": column.logical_column_name, "family": family,
                    "row": isinstance(kind, ROW_TYPES),
                }
            )
        return result

    # --- 集計 -----------------------------------------------------------------

    def page(
        self, user: User, view: TrendView, start: str | None, end: str | None, keyword: str | None, page: int,
        page_size: int = PAGE_SIZE,
    ) -> dict[str, Any]:
        if not self.can_view(user, view):
            raise HTTPException(status_code=404)
        managed = self.db.get(ManagedTable, view.table_id)
        table = self.editor._physical_table(managed)
        self._check_current(view, managed, table)
        columns = self._columns(managed, table)
        months, note = self._period(view, table, start, end)
        keyword = (keyword or "").strip()
        conditions = [self._between(table.c[view.month_column], months[0], months[-1])] if months else []
        searched = self._search(user, managed, table, columns, view.row_columns, keyword)
        if searched is not None:
            conditions.append(searched)
        row_columns = [table.c[name] for name in view.row_columns]
        keys_stmt = select(*row_columns).where(*conditions).distinct()
        total = self.db.scalar(select(func.count()).select_from(keys_stmt.subquery())) if months else 0
        pages = max(1, -(-(total or 0) // page_size))
        page = min(max(page, 1), pages)
        keys = [
            tuple(row)
            for row in self.db.execute(
                keys_stmt.order_by(*row_columns).offset((page - 1) * page_size).limit(page_size)
            )
        ] if months else []
        cells = self._aggregate(view, table, row_columns, keys, months)
        standards, standard_label = self._standards(user, view, managed, keys, months)
        labels = [self._labels(user, managed, columns[name], {key[index] for key in keys}) for index, name in enumerate(view.row_columns)]
        rows = []
        for key in keys:
            row = Row(key, [label.get(value, "") for label, value in zip(labels, key, strict=True)])
            found = standards.get(key[view.row_columns.index(view.standard_reference)]) if standard_label else None
            previous = None
            for index, month in enumerate(months):
                cell = cells.get((key, month), Cell())
                if found is not None:
                    cell.standard, cell.partial = found[index]
                cell.revised = None not in (previous, cell.standard) and previous != cell.standard
                previous = row.standard = cell.standard
                self._judge(view, cell)
                row.cells.append(cell)
                row.links.append(self._link(view, table, key, month))
            row.chart = self._chart(view, row, months, columns)
            rows.append(row)
        return {
            "view": view, "table": managed, "months": months, "rows": rows, "total": total or 0, "page": page,
            "pages": pages, "keyword": keyword, "note": note, "standard_label": standard_label,
            "dated": bool(standard_label and view.standard_from),
            "headers": [columns[name].logical_column_name for name in view.row_columns],
            "numerator": columns[view.numerator_column].logical_column_name,
            "denominator": columns[view.denominator_column].logical_column_name,
        }

    def _check_current(self, view: TrendView, managed: ManagedTable, table) -> None:
        columns = self._columns(managed, table)
        used = {view.month_column, view.numerator_column, view.denominator_column, *view.row_columns}
        missing = sorted(used - set(columns))
        if missing:
            raise TrendError("設定した列がテーブルにありません: " + ", ".join(missing))
        if not isinstance(table.c[view.month_column].type, (Date, DateTime)):
            raise TrendError("年月の列が日付ではありません。")
        if any(not isinstance(table.c[name].type, (Numeric, Integer)) for name in (view.numerator_column, view.denominator_column)):
            raise TrendError("分子か分母の列が数値ではありません。")

    def _period(self, view: TrendView, table, start: str | None, end: str | None) -> tuple[list[date], str]:
        column = table.c[view.month_column]
        first, last = parse_month(start), parse_month(end)
        if first is None or last is None:
            lowest, highest = self.db.execute(select(func.min(column), func.max(column))).one()
            if highest is None and first is None and last is None:
                return [], ""
            newest = last or (highest.replace(day=1) if highest else first)
            newest = newest.date() if isinstance(newest, datetime) else newest
            newest = min(max(newest, date(1904, 1, 1)), date(9998, 12, 1))
            if first is None:
                oldest = lowest.replace(day=1) if lowest else newest
                oldest = oldest.date() if isinstance(oldest, datetime) else oldest
                first = max(shift(newest, 1 - DEFAULT_MONTHS), min(oldest, newest))
            last = newest
        if first > last:
            first, last = last, first
        note = ""
        if month_count(first, last) > MAX_MONTHS:
            first = shift(last, 1 - MAX_MONTHS)
            note = f"一度に表示できるのは{MAX_MONTHS}か月までです。終わりの月から{MAX_MONTHS}か月分を表示しています。"
        return [shift(first, index) for index in range(month_count(first, last))], note

    @staticmethod
    def _between(column, first: date, last: date):
        if isinstance(column.type, DateTime):
            return and_(column >= datetime(first.year, first.month, 1), column < datetime.combine(shift(last, 1), datetime.min.time()))
        return and_(column >= first, column < shift(last, 1))

    def _search(self, user, managed, table, columns, names, keyword):
        """コードと、見られる名前から探す。"""
        if not keyword:
            return None
        escaped = "%" + keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        conditions = [cast(table.c[name], String).ilike(escaped, escape="\\") for name in names]
        for name in names:
            for key, texts in self._label_sources(user, managed, columns[name]):
                matches = []
                for text_column, parent in texts:
                    if parent is None:
                        matches.append(text_column.ilike(escaped, escape="\\"))
                    else:
                        reference, parent_key = parent
                        matches.append(reference.in_(select(parent_key).where(text_column.ilike(escaped, escape="\\"))))
                if matches:
                    conditions.append(table.c[name].in_(select(key).where(or_(*matches))))
        return or_(*conditions)

    def _label_sources(self, user: User, managed: ManagedTable, column: ManagedColumn):
        """名前の取り方。参照先にnameがなければ、その先の参照先の名前を並べる（1段だけ）。"""
        target = self._foreign(user, managed, column)
        if target is None:
            return []
        owner, table, key = target
        if "name" in table.c and self.editor._can_read(user, owner, "name"):
            return [(table.c[key], [(table.c["name"], None)])]
        texts = []
        for name, child in self._columns(owner, table).items():
            if not child.is_foreign_key or not self.editor._can_read(user, owner, name):
                continue
            parent = self._foreign(user, owner, child)
            if parent is None:
                continue
            parent_owner, parent_table, parent_key = parent
            if "name" in parent_table.c and self.editor._can_read(user, parent_owner, "name"):
                texts.append((parent_table.c["name"], (table.c[name], parent_table.c[parent_key])))
        return [(table.c[key], texts)] if texts else []

    def _foreign(self, user: User, managed: ManagedTable, column: ManagedColumn):
        if not column.is_foreign_key or not column.foreign_column_name:
            return None
        owner = resolve_managed_table(self.db, column.foreign_table_name or "", managed.schema_name)
        if owner is None or not self.editor._can_read(user, owner, column.foreign_column_name):
            return None
        try:
            table = self.editor._physical_table(owner)
        except HTTPException:
            return None
        # 自分自身を参照する列でも使えるよう、別名にする。
        return (owner, table.alias(), column.foreign_column_name) if column.foreign_column_name in table.c else None

    def _labels(self, user: User, managed: ManagedTable, column: ManagedColumn, values: set) -> dict[Any, str]:
        values = {value for value in values if value is not None}
        result: dict[Any, str] = {}
        for key, texts in self._label_sources(user, managed, column):
            stmt = select(key, *(text_column.label(f"label_{index}") for index, (text_column, _) in enumerate(texts)))
            source = key.table
            for text_column, parent in texts:
                if parent is not None:
                    reference, parent_key = parent
                    source = source.outerjoin(text_column.table, reference == parent_key)
            for row in self.db.execute(stmt.select_from(source).where(key.in_(values))):
                result[row[0]] = " / ".join(str(text) for text in row[1:] if text not in (None, ""))
        return result

    def _aggregate(self, view: TrendView, table, row_columns, keys, months) -> dict[tuple, Cell]:
        if not keys:
            return {}
        month, top, bottom = (table.c[name] for name in (view.month_column, view.numerator_column, view.denominator_column))
        complete = and_(top.is_not(None), bottom.is_not(None))
        year_part, month_part = extract("year", month), extract("month", month)
        result: dict[tuple, Cell] = {}
        for start in range(0, len(keys), KEY_CHUNK_SIZE):
            matches = or_(
                *(
                    and_(*(column.is_not_distinct_from(value) for column, value in zip(row_columns, key, strict=True)))
                    for key in keys[start:start + KEY_CHUNK_SIZE]
                )
            )
            stmt = (
                select(
                    *row_columns, year_part, month_part, func.count(), func.sum(case((complete, 1), else_=0)),
                    func.sum(case((complete, top))), func.sum(case((complete, bottom))),
                )
                .where(self._between(month, months[0], months[-1]), matches)
                .group_by(*row_columns, year_part, month_part)
            )
            for row in self.db.execute(stmt):
                *key, year, number, records, done, numerator, denominator = row
                cell = Cell(records=records, complete=int(done or 0))
                # 行ごとの割合の平均ではなく、合計同士で割る。
                if denominator is not None:
                    top_sum, bottom_sum = Decimal(str(numerator)), Decimal(str(denominator))
                    if top_sum.is_finite() and bottom_sum.is_finite() and bottom_sum:
                        cell.value = top_sum / bottom_sum
                result[(tuple(key), date(int(year), int(number), 1))] = cell
        return result

    def _standards(
        self, user: User, view: TrendView, managed: ManagedTable, keys, months: list[date]
    ) -> tuple[dict[Any, list[tuple[Decimal | None, bool]]], str]:
        """月ごとの（標準, 月の途中で変わるか）。見る権限がなければ使わない。"""
        if not view.standard_reference:
            return {}, ""
        owner = resolve_managed_table(self.db, view.standard_table or "", managed.schema_name)
        used = [view.standard_key, view.standard_result]
        used += [name for name in (view.standard_from, view.standard_to) if name]
        if owner is None or not self.editor._can_read(user, owner, *used):
            return {}, ""
        table = self.editor._physical_table(owner)
        columns = self._columns(owner, table)
        if not set(used) <= set(columns):
            return {}, ""
        position = view.row_columns.index(view.standard_reference)
        values = {key[position] for key in keys if key[position] is not None}
        key, result = table.c[view.standard_key], table.c[view.standard_result]
        label = columns[view.standard_result].logical_column_name
        stmt = select(key, result).where(key.in_(values))
        if not view.standard_from:
            current = {row[0]: to_decimal(row[1]) for row in self.db.execute(stmt)}
            return {name: [(value, False)] * len(months) for name, value in current.items()}, label
        if not months:
            return {}, label
        start = table.c[view.standard_from]
        stmt = stmt.add_columns(start).where(start < shift(months[-1], 1))
        if view.standard_to:
            stmt = stmt.add_columns(table.c[view.standard_to])
        revisions: dict[Any, list[Revision]] = {}
        for row in self.db.execute(stmt):
            end = row[3] if view.standard_to else None
            revisions.setdefault(row[0], []).append(Revision(to_date(row[2]), to_date(end), to_decimal(row[1])))
        return {name: [standard_at(rows, month) for month in months] for name, rows in revisions.items()}, label

    @staticmethod
    def _judge(view: TrendView, cell: Cell) -> None:
        standard = cell.standard
        if cell.value is None or not standard:
            return
        exact = (cell.value / standard - 1) * 100
        cell.difference = rounded(exact, 1)
        exact = abs(exact)
        direction = "high" if cell.value > standard else "low"
        if exact > Decimal(str(view.alert_pct)):
            cell.level = f"alert-{direction}"
        elif exact > Decimal(str(view.warning_pct)):
            cell.level = f"warning-{direction}"

    def _chart(self, view: TrendView, row: Row, months: list[date], columns) -> dict[str, Any]:
        """行を選んだときに、画面がグラフを描くための値。"""
        titles = [label or ("（空欄）" if code in (None, "") else str(code)) for label, code in zip(row.labels, row.key, strict=True)]
        return {
            "title": " / ".join(titles),
            "unit": f"{columns[view.numerator_column].logical_column_name} ÷ {columns[view.denominator_column].logical_column_name}",
            "digits": view.digits,
            "standards": [float(cell.standard) if cell.standard is not None else None for cell in row.cells],
            "partial": [cell.partial for cell in row.cells],
            "standardName": "標準（当時の値）" if view.standard_from else "標準（今の値）",
            "months": [f"{month.year}/{month.month}" for month in months],
            "values": [float(cell.value) if cell.value is not None else None for cell in row.cells],
            "states": [STATE_LABELS.get(cell.state, "") for cell in row.cells],
        }

    def _link(self, view: TrendView, table, key: tuple, month: date) -> str:
        """その月の行だけを、実データ編集で開く。"""
        last = month_end(month).isoformat()
        is_time = isinstance(table.c[view.month_column].type, DateTime)
        filters: dict[str, Any] = {
            name: {"operator": "empty"} if value in (None, "") else self.editor._json_value(value)
            for name, value in zip(view.row_columns, key, strict=True)
        }
        filters[view.month_column] = {
            "operator": "between", "value": month.isoformat() + ("T00:00:00" if is_time else ""),
            "value_to": last + ("T23:59:59" if is_time else ""),
        }
        return f"/data-editor?table={view.table_id}&row={quote(json.dumps(filters, ensure_ascii=False))}"

    @staticmethod
    def number(view: TrendView, value: Decimal | None) -> str:
        if value is None:
            return ""
        return f"{rounded(value, view.digits):,f}"

    def export_csv(self, user: User, view: TrendView, start, end, keyword) -> str:
        data = self.page(user, view, start, end, keyword, 1, MAX_EXPORT_ROWS)
        output = io.StringIO()
        writer = csv.writer(output)
        # 標準が月で変わるときは、月ごとの標準を後ろに並べる。
        dated, compared = data["dated"], bool(data["standard_label"]) and not data["dated"]
        head = []
        for label in data["headers"]:
            head += [label, f"{label}（名前）"]
        months = [month.strftime("%Y-%m") for month in data["months"]]
        later = [f"{data['standard_label']} {month}" for month in months] if dated else []
        writer.writerow(head + ([data["standard_label"]] if compared else []) + months + later)
        for row in data["rows"]:
            values = []
            for code, label in zip(row.key, row.labels, strict=True):
                values += [self.editor._json_value(code), label]
            cells = [self.number(view, cell.value).replace(",", "") if cell.value is not None else (STATE_LABELS["invalid"] if cell.records else "") for cell in row.cells]
            standard = [self.number(view, row.standard).replace(",", "")] if compared else []
            later = [self.number(view, cell.standard).replace(",", "") for cell in row.cells] if dated else []
            writer.writerow(values + standard + cells + later)
        if data["pages"] > 1:
            writer.writerow([f"{MAX_EXPORT_ROWS}行を超えたため、以降は省略しました。"])
        return "﻿" + output.getvalue()


def serialize_audit(view: TrendView) -> dict[str, Any]:
    data = serialize_row(view, [
        "table_id", "name", "description", "month_column", "row_columns", "numerator_column", "denominator_column",
        *STANDARD_FIELDS, *PERIOD_FIELDS, "digits", "warning_pct", "alert_pct", "is_active", "version",
    ])
    return {name: str(value) if isinstance(value, Decimal) else value for name, value in data.items()}
