from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from sqlalchemy import Date, DateTime, select
from sqlalchemy.orm import Session, selectinload

from app.models.input_rule import InputRule
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.managed_table_period import ManagedTablePeriod, ManagedTablePeriodProtection
from app.models.user import User
from app.services.audit_service import AuditService, serialize_row
from app.services.data_editor_rules import resolve_managed_table
from app.services.data_editor_service import DataEditorService
from app.services.formula_engine import MAX_ASOF_CONDITIONS, FormulaError, asof_specs
from app.services.metadata_base import LOCK_ERROR, FieldSpec, MetadataPermissionMixin
from app.services.period_versions import is_unique_together

PERIOD_FIELDS = [
    FieldSpec("key_columns", "版を区別する列", required=True),
    FieldSpec("from_column", "適用開始日の列", required=True),
    FieldSpec("to_column", "適用終了日の列"),
    FieldSpec("protected", "適用が始まった版を守る", type="checkbox"),
]
COLUMN_NAMES = ("key_columns", "from_column", "to_column")
AUDIT_FIELDS = ["table_id", *COLUMN_NAMES, "version"]


class TablePeriodService(MetadataPermissionMixin):
    """LOOKUPASOF で使う、表ごとの適用期間の設定。"""

    def __init__(self, db: Session):
        self.db = db
        self.editor = DataEditorService(db)
        self.audit = AuditService(db)

    def get(self, table_id: int) -> ManagedTablePeriod | None:
        return self.db.get(ManagedTablePeriod, table_id)

    def protected(self, table_id: int) -> bool:
        return self.db.get(ManagedTablePeriodProtection, table_id) is not None

    def _snapshot(self, row: ManagedTablePeriod) -> dict[str, Any]:
        return serialize_row(row, AUDIT_FIELDS) | {"protected": self.protected(row.table_id)}

    def table(self, table_id: int) -> ManagedTable:
        return self.editor._managed_table(table_id)

    def options(self, managed: ManagedTable) -> list[dict[str, Any]]:
        try:
            table = self.editor._physical_table(managed)
        except HTTPException:
            return []
        return [
            {
                "name": column.physical_column_name, "label": column.logical_column_name,
                "date": isinstance(table.c[column.physical_column_name].type, (Date, DateTime)),
            }
            for column in managed.columns
            if column.is_active and column.column_kind != "calculated" and column.physical_column_name in table.c
        ]

    def validate(self, managed: ManagedTable, data: dict[str, Any]) -> dict[str, str]:
        errors = {item.name: "必須項目です。" for item in PERIOD_FIELDS if item.required and not data[item.name]}
        if errors:
            return errors
        options = {item["name"]: item for item in self.options(managed)}
        keys, start, end = data["key_columns"], data["from_column"], data["to_column"]
        if any(name not in options for name in keys):
            return {"key_columns": "このテーブルの列から選んでください。"}
        if len(keys) > MAX_ASOF_CONDITIONS:
            return {"key_columns": f"{MAX_ASOF_CONDITIONS}列までです。"}
        for name, value in (("from_column", start), ("to_column", end)):
            if value and not options.get(value, {}).get("date"):
                return {name: "日付の列から選んでください。"}
            if value in keys:
                return {name: "版を区別する列とは別の列を選んでください。"}
        if start == end:
            return {"to_column": "適用開始日とは別の列を選んでください。"}
        if not is_unique_together(self.editor._physical_table(managed), {*keys, start}):
            return {"from_column": "版を区別する列と適用開始日の組み合わせに、一意制約がありません。"}
        return {}

    def _users(self, managed: ManagedTable) -> tuple[list[str], list[str]]:
        """この表をLOOKUPASOFで使っている、（有効な入力ルール, 計算列）の名前。"""
        def uses(formula: str, owner: ManagedTable) -> bool:
            try:
                specs = asof_specs(formula)
            except FormulaError:
                return False
            targets = (resolve_managed_table(self.db, spec.table_name, owner.schema_name) for spec in specs)
            return any(target is not None and target.id == managed.id for target in targets)

        rules = self.db.execute(
            select(InputRule, ManagedTable)
            .join(ManagedTable, ManagedTable.id == InputRule.table_id)
            .where(InputRule.status == "active", InputRule.expression.contains("LOOKUPASOF"))
        ).all()
        columns = self.db.scalars(
            select(ManagedColumn)
            .options(selectinload(ManagedColumn.table))
            .where(ManagedColumn.is_active.is_(True), ManagedColumn.calculation_formula.contains("LOOKUPASOF"))
        ).all()
        return (
            [rule.name for rule, owner in rules if uses(rule.expression, owner)],
            [
                f"{column.table.logical_table_name}の{column.logical_column_name}"
                for column in columns
                if uses(column.calculation_formula, column.table)
            ],
        )

    def _usage_error(self, managed: ManagedTable, changed_keys: bool) -> str | None:
        rules, columns = self._users(managed)
        if rules:
            return "入力ルールで使用中です。先にルールを停止してください: " + ", ".join(rules)
        if changed_keys and columns:
            return "計算列で使用中です。先に計算式を直してください: " + ", ".join(columns)
        return None

    def save(self, user: User, table_id: int, form: dict[str, Any], key_columns: list[str]):
        self.ensure_can_edit(user)
        managed = self.table(table_id)
        data = {
            "key_columns": list(dict.fromkeys(name for name in key_columns if name)),
            "from_column": str(form.get("from_column") or "").strip() or None,
            "to_column": str(form.get("to_column") or "").strip() or None,
        }
        protected = str(form.get("protected") or "") in {"on", "true"}
        row = self.get(table_id)
        errors = self.validate(managed, data)
        if str(form.get("version") or "") != (str(row.version) if row else ""):
            errors["_global"] = LOCK_ERROR
        elif row and not errors and any(getattr(row, name) != value for name, value in data.items()):
            usage = self._usage_error(managed, sorted(row.key_columns) != sorted(data["key_columns"]))
            if usage:
                errors["_global"] = usage
        if errors:
            return None, errors
        before = self._snapshot(row) if row else None
        if row is None:
            row = ManagedTablePeriod(table_id=table_id, created_by=user.id, version=1)
            self.db.add(row)
        else:
            row.version += 1
        for name, value in data.items():
            setattr(row, name, value)
        row.updated_by = user.id
        self._set_protection(table_id, protected, user)
        self.db.flush()
        self.audit.record(
            "table_period", table_id, "UPDATE" if before else "INSERT", before, self._snapshot(row), user.id
        )
        self.db.commit()
        return row, {}

    def _set_protection(self, table_id: int, protected: bool, user: User) -> None:
        current = self.db.get(ManagedTablePeriodProtection, table_id)
        if protected and current is None:
            self.db.add(ManagedTablePeriodProtection(table_id=table_id, created_by=user.id))
        elif not protected and current is not None:
            self.db.delete(current)

    def delete(self, user: User, table_id: int, version: str) -> str | None:
        self.ensure_can_edit(user)
        managed = self.table(table_id)
        row = self.get(table_id)
        if row is None or str(row.version) != version:
            return LOCK_ERROR
        usage = self._usage_error(managed, True)
        if usage:
            return usage
        before = self._snapshot(row)
        self._set_protection(table_id, False, user)
        self.db.delete(row)
        self.db.flush()
        self.audit.record("table_period", table_id, "DELETE", before, None, user.id)
        self.db.commit()
        return None
