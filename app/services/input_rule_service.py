from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import Boolean, Date, DateTime, Integer, Numeric, Table, UniqueConstraint, select
from sqlalchemy.orm import Session

from app.models.input_rule import InputRule
from app.models.managed_table import ManagedTable
from app.models.user import User
from app.services.audit_service import AuditService, serialize_row
from app.services.data_editor_rules import compile_rule, resolve_managed_table
from app.services.data_editor_service import DataEditorService
from app.services.formula_engine import FormulaError, is_condition, lookup_specs, parse_formula
from app.services.metadata_base import (
    LOCK_ERROR,
    FieldSpec,
    MetadataPermissionMixin,
    normalize_form,
    validate_required_and_lengths,
)

RULE_FIELDS = [
    FieldSpec("name", "ルール名", required=True, max_length=255),
    FieldSpec("target_column_id", "対象列", type="number", required=True),
    FieldSpec("expression", "条件式（真なら入力可）", type="textarea", required=True, max_length=2000),
    FieldSpec("message", "エラー文", required=True, max_length=255),
]
RULE_TRANSITIONS = {
    "draft": ("active", "disabled"),
    "active": ("disabled",),
    "disabled": ("draft",),
}
CHECK_BATCH_SIZE = 1000
CHECK_SAMPLE_SIZE = 20


@dataclass(frozen=True)
class RuleCheckResult:
    rule: InputRule
    checked: int
    violations: int
    samples: list[str]


def _type_family(column) -> str:
    if isinstance(column.type, Boolean):
        return "boolean"
    if isinstance(column.type, (Integer, Numeric)):
        return "number"
    if isinstance(column.type, (Date, DateTime)):
        return "date"
    return "text"


def _is_unique(table: Table, name: str) -> bool:
    if [column.name for column in table.primary_key.columns] == [name]:
        return True
    if any(index.unique and [column.name for column in index.columns] == [name] for index in table.indexes):
        return True
    return any(
        isinstance(constraint, UniqueConstraint)
        and [column.name for column in constraint.columns] == [name]
        for constraint in table.constraints
    )


def rules_using_column(db: Session, managed: ManagedTable, column_name: str) -> list[str]:
    """停止中を除く入力ルールのうち、指定した列を使うものの名前を返す。"""
    found = []
    rows = db.execute(
        select(InputRule, ManagedTable)
        .join(ManagedTable, ManagedTable.id == InputRule.table_id)
        .where(InputRule.status != "disabled")
    ).all()
    for rule, owner in rows:
        try:
            formula = parse_formula(rule.expression)
            specs = lookup_specs(formula)
        except FormulaError:
            continue
        used = owner.id == managed.id and column_name in formula.references
        for spec in specs:
            if column_name in {spec.key_column, spec.result_column}:
                target = resolve_managed_table(db, spec.table_name, owner.schema_name)
                used = used or (target is not None and target.id == managed.id)
        if used:
            found.append(rule.name)
    return found


class InputRuleService(MetadataPermissionMixin):
    def __init__(self, db: Session):
        self.db = db
        self.editor = DataEditorService(db)
        self.audit = AuditService(db)

    def list(self, user: User, table_id: int) -> list[InputRule]:
        self.ensure_can_view(user)
        return list(
            self.db.scalars(
                select(InputRule).where(InputRule.table_id == table_id).order_by(InputRule.id)
            )
        )

    def get(self, table_id: int, rule_id: int) -> InputRule | None:
        row = self.db.get(InputRule, rule_id)
        return row if row and row.table_id == table_id else None

    @staticmethod
    def allowed_statuses(status: str) -> tuple[str, ...]:
        return RULE_TRANSITIONS.get(status, ())

    def normalize(self, form: dict[str, Any]) -> dict[str, Any]:
        cleaned = dict(form)
        if not str(cleaned.get("target_column_id") or "").isdigit():
            cleaned["target_column_id"] = None
        return normalize_form(cleaned, RULE_FIELDS)

    def validate(self, table_id: int, data: dict[str, Any]) -> dict[str, str]:
        errors = validate_required_and_lengths(data, RULE_FIELDS)
        if errors:
            return errors
        managed = self.editor._managed_table(table_id)
        table = self.editor._physical_table(managed)
        physical_names = {
            column.physical_column_name
            for column in managed.columns
            if column.is_active
            and column.column_kind != "calculated"
            and column.physical_column_name in table.c
        }
        target = next((column for column in managed.columns if column.id == data["target_column_id"]), None)
        if target is None or target.physical_column_name not in physical_names:
            errors["target_column_id"] = "このテーブルの通常列から選んでください。"
        try:
            formula = parse_formula(data["expression"])
            if not is_condition(formula):
                raise FormulaError("比較、AND、OR、NOT、ISBLANKなど、真偽になる式を入力してください。")
            unknown = formula.references - physical_names
            if unknown:
                raise FormulaError("存在する通常列だけを参照できます: " + ", ".join(sorted(unknown)))
            if target is not None and target.physical_column_name not in formula.references:
                raise FormulaError(f"条件式で対象列 [{target.physical_column_name}] を参照してください。")
            for spec in lookup_specs(formula):
                self._validate_lookup(managed, table, spec)
        except FormulaError as exc:
            errors["expression"] = str(exc)
        return errors

    def _validate_lookup(self, managed: ManagedTable, table: Table, spec) -> None:
        target = resolve_managed_table(self.db, spec.table_name, managed.schema_name)
        if target is None:
            raise FormulaError(f"参照先テーブルを管理対象から特定できません: {spec.table_name}")
        registered = {
            column.physical_column_name
            for column in self.editor._managed_table(target.id).columns
            if column.is_active and column.column_kind != "calculated"
        }
        target_table = self.editor._physical_table(target)
        missing = {spec.key_column, spec.result_column} - (registered & set(target_table.c.keys()))
        if missing:
            raise FormulaError("参照先に列がありません: " + ", ".join(sorted(missing)))
        if not _is_unique(target_table, spec.key_column):
            raise FormulaError(
                f"LOOKUPの検索列は、主キーか一意制約のある列にしてください: {spec.key_column}"
            )
        if _type_family(target_table.c[spec.key_column]) != _type_family(table.c[spec.local_reference]):
            raise FormulaError(
                f"LOOKUPの検索列と現在列の型が異なります: {spec.key_column}, {spec.local_reference}"
            )

    def create(self, user: User, table_id: int, form: dict[str, Any]):
        self.ensure_can_edit(user)
        data = self.normalize(form)
        errors = self.validate(table_id, data)
        if errors:
            return None, errors
        row = InputRule(
            **data, table_id=table_id, status="draft", created_by=user.id, updated_by=user.id, version=1
        )
        self.db.add(row)
        self.db.flush()
        self.audit.record("input_rule", row.id, "INSERT", None, serialize_row(row), user.id)
        self.db.commit()
        return row, {}

    def update(self, user: User, row: InputRule, form: dict[str, Any]) -> dict[str, str]:
        self.ensure_can_edit(user)
        if str(form.get("version")) != str(row.version):
            return {"_global": LOCK_ERROR}
        if row.status != "draft":
            return {"_global": "作成中のルールだけ編集できます。"}
        data = self.normalize(form)
        errors = self.validate(row.table_id, data)
        if errors:
            return errors
        before = serialize_row(row)
        for key, value in data.items():
            setattr(row, key, value)
        self._save(user, row, before)
        return {}

    def change_status(
        self, user: User, row: InputRule, status: str, version: str, confirmed: bool
    ) -> tuple[RuleCheckResult | None, str | None]:
        """状態を変える。違反が残り未確認の場合は、変更せず検査結果だけを返す。"""
        self.ensure_can_edit(user)
        if str(version) != str(row.version):
            return None, LOCK_ERROR
        if status not in self.allowed_statuses(row.status):
            return None, "この状態へは変更できません。画面を開き直して確認してください。"
        if status == "active":
            errors = self.validate(
                row.table_id, {field.name: getattr(row, field.name) for field in RULE_FIELDS}
            )
            if errors:
                return None, " ".join(errors.values())
            result = self.check(user, row)
            if result.violations and not confirmed:
                return result, None
        before = serialize_row(row)
        row.status = status
        self._save(user, row, before)
        return None, None

    def _save(self, user: User, row: InputRule, before: dict) -> None:
        row.updated_by = user.id
        row.version += 1
        self.db.flush()
        self.db.refresh(row)
        self.audit.record("input_rule", row.id, "UPDATE", before, serialize_row(row), user.id)
        self.db.commit()

    def check(self, user: User, row: InputRule) -> RuleCheckResult:
        self.ensure_can_edit(user)
        managed, table, _, pk_names = self.editor.describe(row.table_id)
        rule = compile_rule(row, managed)
        references = rule.formula.references if rule.formula else frozenset()
        names = list(dict.fromkeys([*pk_names, *sorted(references & set(table.c.keys()))]))
        stmt = select(*(table.c[name] for name in names)).order_by(*(table.c[name] for name in pk_names))
        checked = violations = 0
        samples: list[str] = []
        stream = self.db.execute(stmt.execution_options(yield_per=CHECK_BATCH_SIZE))
        for batch in stream.mappings().partitions():
            rows = [(dict(item), None) for item in batch]
            for (values, _), errors in zip(
                rows, self.editor._rule_violations(managed, [rule], rows), strict=True
            ):
                checked += 1
                if errors:
                    violations += 1
                    if len(samples) < CHECK_SAMPLE_SIZE:
                        samples.append(", ".join(f"{name}={values[name]}" for name in pk_names))
        return RuleCheckResult(row, checked, violations, samples)
