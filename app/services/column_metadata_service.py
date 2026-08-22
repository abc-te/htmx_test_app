import csv
import io
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.user import User
from app.repositories.metadata_repository import ManagedColumnRepository, ManagedTableRepository
from app.services.audit_service import AuditService, serialize_row
from app.services.metadata_base import (
    LOCK_ERROR,
    FieldSpec,
    MetadataPermissionMixin,
    commit_with_integrity,
    normalize_form,
    validate_required_and_lengths,
)
from app.services.formula_engine import FormulaError, lookup_specs, parse_formula

COLUMN_FIELDS = [
    FieldSpec("physical_column_name", "物理列名", required=True, max_length=128),
    FieldSpec("logical_column_name", "論理列名", required=True, max_length=255),
    FieldSpec(
        "column_kind",
        "列の種類",
        type="select",
        required=True,
        choices=(("physical", "通常列"), ("calculated", "計算列")),
    ),
    FieldSpec("calculation_formula", "計算式", type="textarea"),
    FieldSpec("description", "説明", type="textarea"),
    FieldSpec("data_type", "データ型", required=True, max_length=100),
    FieldSpec("data_length", "長さ", type="number"),
    FieldSpec("numeric_precision", "桁数", type="number"),
    FieldSpec("numeric_scale", "小数桁", type="number"),
    FieldSpec("is_nullable", "NULL可", type="checkbox"),
    FieldSpec("is_primary_key", "PK", type="checkbox"),
    FieldSpec("is_unique", "一意", type="checkbox"),
    FieldSpec("is_foreign_key", "FK", type="checkbox"),
    FieldSpec("foreign_table_name", "参照テーブル", max_length=128),
    FieldSpec("foreign_column_name", "参照列", max_length=128),
    FieldSpec("default_value", "デフォルト値", max_length=255),
    FieldSpec("input_format", "入力形式", max_length=255),
    FieldSpec("unit", "単位", max_length=100),
    FieldSpec("value_range", "値域", max_length=255),
    FieldSpec("confidentiality_level", "機密区分", max_length=100),
    FieldSpec("remarks", "備考", type="textarea"),
    FieldSpec("sort_order", "表示順", type="number"),
    FieldSpec("is_active", "有効", type="checkbox"),
]


class ColumnMetadataService(MetadataPermissionMixin):
    def __init__(self, db: Session):
        self.db = db
        self.repo = ManagedColumnRepository(db)
        self.tables = ManagedTableRepository(db)
        self.audit = AuditService(db)

    def list(self, user: User, table_id: int, active="active"):
        self.ensure_can_view(user)
        return self.repo.list_by_table(table_id, active)

    def normalize(self, form: dict[str, Any]) -> dict[str, Any]:
        data = normalize_form(form, COLUMN_FIELDS)
        data["column_kind"] = data.get("column_kind") or "physical"
        if data["column_kind"] != "calculated":
            data["calculation_formula"] = None
        data["is_nullable"] = data.get("is_nullable", False)
        return data

    def validate(self, table_id: int, data: dict[str, Any], row_id: int | None = None) -> dict[str, str]:
        errors = validate_required_and_lengths(data, COLUMN_FIELDS)
        if not self.tables.get(table_id):
            errors["_global"] = "対象テーブルが見つかりません。"
        if data.get("physical_column_name"):
            existing = self.repo.get_by_identity(table_id, data["physical_column_name"])
            if existing and existing.id != row_id:
                errors["physical_column_name"] = "このテーブルで同じ物理列名は既に使用されています。"
        if data.get("column_kind") not in {"physical", "calculated"}:
            errors["column_kind"] = "列の種類が正しくありません。"
        if data.get("column_kind") == "calculated":
            formula_source = data.get("calculation_formula") or ""
            try:
                formula = parse_formula(formula_source)
                physical_names = {
                    column.physical_column_name
                    for column in self.repo.list_by_table(table_id, "all")
                    if column.is_active
                    and column.column_kind != "calculated"
                    and column.id != row_id
                }
                unknown = formula.references - physical_names
                if unknown:
                    errors["calculation_formula"] = (
                        "存在する通常列だけを参照できます: " + ", ".join(sorted(unknown))
                    )
                for lookup in lookup_specs(formula):
                    target_name = lookup.table_name.split(".")[-1]
                    target = self.db.scalar(
                        select(ManagedTable).where(
                            ManagedTable.physical_table_name == target_name,
                            ManagedTable.is_active.is_(True),
                        )
                    )
                    if target is None:
                        errors["calculation_formula"] = (
                            f"参照先テーブルが管理対象にありません: {lookup.table_name}"
                        )
                        break
                    target_columns = {
                        column.physical_column_name
                        for column in self.repo.list_by_table(target.id)
                        if column.column_kind != "calculated"
                    }
                    missing = {lookup.key_column, lookup.result_column} - target_columns
                    if missing:
                        errors["calculation_formula"] = (
                            "参照先に列がありません: " + ", ".join(sorted(missing))
                        )
                        break
            except FormulaError as exc:
                errors["calculation_formula"] = str(exc)
        return errors

    def create(self, user: User, table_id: int, form: dict[str, Any]):
        self.ensure_can_edit(user)
        data = self.normalize(form)
        errors = self.validate(table_id, data)
        if errors:
            return None, errors
        row = ManagedColumn(**data, table_id=table_id, created_by=user.id, updated_by=user.id, version=1)
        self.repo.add(row)
        self.db.flush()
        self.audit.record("managed_column", row.id, "INSERT", None, serialize_row(row), user.id)
        integrity = commit_with_integrity(
            self.db, {"physical_column_name": "このテーブルで同じ物理列名は既に使用されています。"}
        )
        return (None, integrity) if integrity else (row, {})

    def update(self, user: User, table_id: int, column_id: int, form: dict[str, Any]):
        self.ensure_can_edit(user)
        row = self.repo.get(column_id)
        if not row or row.table_id != table_id:
            return None, {"_global": "対象データが見つかりません。"}
        if int(form.get("version", 0) or 0) != row.version:
            return row, {"_global": LOCK_ERROR}
        data = self.normalize(form)
        errors = self.validate(table_id, data, row.id)
        if errors:
            return row, errors
        before = serialize_row(row)
        for key, value in data.items():
            setattr(row, key, value)
        row.updated_by = user.id
        row.version += 1
        self.db.flush()
        self.audit.record("managed_column", row.id, "UPDATE", before, serialize_row(row), user.id)
        integrity = commit_with_integrity(
            self.db, {"physical_column_name": "このテーブルで同じ物理列名は既に使用されています。"}
        )
        return (row, integrity) if integrity else (row, {})

    def disable(self, user: User, table_id: int, column_id: int):
        self.ensure_can_edit(user)
        row = self.repo.get(column_id)
        if not row or row.table_id != table_id:
            return None
        before = serialize_row(row)
        row.is_active = False
        row.updated_by = user.id
        row.version += 1
        self.audit.record("managed_column", row.id, "DISABLE", before, serialize_row(row), user.id)
        self.db.commit()
        return row

    def export_csv(self, user: User, table_id: int, active="active") -> str:
        rows = self.list(user, table_id, active)
        output = io.StringIO()
        headers = [field.name for field in COLUMN_FIELDS]
        writer = csv.writer(output)
        writer.writerow(headers)
        for row in rows:
            writer.writerow([getattr(row, name) for name in headers])
        return "\ufeff" + output.getvalue()

    def import_csv(self, user: User, table_id: int, content: bytes):
        self.ensure_can_import(user)
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
        pending = []
        errors = []
        for line, item in enumerate(reader, start=2):
            data = self.normalize(item)
            existing = self.repo.get_by_identity(table_id, data.get("physical_column_name") or "")
            row_errors = self.validate(table_id, data, existing.id if existing else None)
            if row_errors:
                errors.append({"line": line, "errors": row_errors})
            pending.append((data, existing))
        if errors:
            return 0, errors
        count = 0
        for data, existing in pending:
            if existing:
                before = serialize_row(existing)
                for key, value in data.items():
                    setattr(existing, key, value)
                existing.updated_by = user.id
                existing.version += 1
                self.audit.record("managed_column", existing.id, "IMPORT", before, serialize_row(existing), user.id)
            else:
                row = ManagedColumn(**data, table_id=table_id, created_by=user.id, updated_by=user.id, version=1)
                self.repo.add(row)
                self.db.flush()
                self.audit.record("managed_column", row.id, "IMPORT", None, serialize_row(row), user.id)
            count += 1
        self.db.commit()
        return count, []
