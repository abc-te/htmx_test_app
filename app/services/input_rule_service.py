from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, Date, DateTime, Integer, Numeric, Table, Time, UniqueConstraint, Uuid, func, select, update
from sqlalchemy.orm import Session, selectinload

from app.models.input_rule import InputRule
from app.models.input_rule_violation import InputRuleCheck, InputRuleViolation
from app.models.managed_table import ManagedTable
from app.models.managed_table_period import ManagedTablePeriod
from app.models.user import User
from app.services.audit_service import AuditService, serialize_row
from app.services.data_editor_rules import compile_rule, own_table_names, resolve_managed_table
from app.services.data_editor_periods import check_asof
from app.services.data_editor_service import DataEditorService
from app.services.data_editor_violations import utcnow
from app.services.formula_engine import (
    MAX_AGGREGATE_CONDITIONS,
    MAX_FORMULA_LENGTH,
    FormulaError,
    aggregate_specs,
    asof_specs,
    is_condition,
    lookup_specs,
    parse_formula,
)
from app.services import rule_builder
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
    FieldSpec("expression", "条件式", type="textarea", required=True, max_length=MAX_FORMULA_LENGTH),
    FieldSpec("message", "エラー文", required=True, max_length=255),
]
RULE_TRANSITIONS = {
    "draft": ("active", "disabled"),
    "active": ("disabled",),
    "disabled": ("draft",),
}
CHECK_BATCH_SIZE = 1000
CHECK_SAMPLE_SIZE = 20
MAX_RECORDED_VIOLATIONS = 5000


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
    if isinstance(column.type, Uuid):
        return "uuid"
    if isinstance(column.type, Time):
        return "time"
    return "text"


def _metadata_family(data_type: str) -> str:
    """画面の選択肢の絞り込みに使う。最終的な判定は実テーブルの型で行う。"""
    name = (data_type or "").lower().split("(")[0].strip()
    if name in {"boolean", "bool"}:
        return "boolean"
    if name.startswith(("int", "bigint", "smallint", "numeric", "decimal", "float", "double", "real")):
        return "number"
    if name.startswith(("date", "timestamp")):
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
            aggregates = aggregate_specs(formula)
            periods = asof_specs(formula)
        except FormulaError:
            continue
        used = owner.id == managed.id and column_name in formula.references
        setting = db.get(ManagedTablePeriod, managed.id)
        for spec in periods:
            if column_name in spec.columns | (setting.columns if setting else set()):
                target = resolve_managed_table(db, spec.table_name, owner.schema_name)
                used = used or (target is not None and target.id == managed.id)
        for spec in [*specs, *aggregates]:
            columns = getattr(spec, "columns", None) or {
                getattr(spec, "key_column", ""), getattr(spec, "result_column", "")
            }
            if column_name in columns:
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
            own = own_table_names(managed)
            used = set(formula.references)
            for spec in aggregate_specs(formula):
                self._validate_aggregate(managed, table, spec)
                if spec.table_name in own:
                    used |= spec.columns
            if target is not None and target.physical_column_name not in used:
                raise FormulaError(f"条件式で対象列 [{target.physical_column_name}] を参照してください。")
            for spec in lookup_specs(formula):
                self._validate_lookup(managed, table, spec)
            for spec in asof_specs(formula):
                self._validate_asof(managed, table, spec)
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

    def _validate_asof(self, managed: ManagedTable, table: Table, spec) -> None:
        target_table = self.editor._physical_table(check_asof(self.db, managed, spec))
        missing = spec.columns - set(target_table.c.keys())
        if missing:
            raise FormulaError("参照先に列がありません: " + ", ".join(sorted(missing)))
        if _type_family(table.c[spec.basis]) != "date":
            raise FormulaError(f"LOOKUPASOFの基準日は、日付の列にしてください: {spec.basis}")
        for column, node in spec.conditions:
            if node[0] == "reference":
                if _type_family(target_table.c[column]) != _type_family(table.c[node[1]]):
                    raise FormulaError(f"条件の列と比べる列の種類が異なります: {column}, {node[1]}")
                continue
            try:
                self.editor._coerce(target_table.c[column], node[1])
            except ValueError as exc:
                raise FormulaError(f"条件の値が、列の種類に合っていません: {column}") from exc

    def _validate_aggregate(self, managed: ManagedTable, table: Table, spec) -> None:
        target = resolve_managed_table(self.db, spec.table_name, managed.schema_name)
        if target is None:
            raise FormulaError(f"集計する表を管理対象から特定できません: {spec.table_name}")
        registered = {
            column.physical_column_name
            for column in self.editor._managed_table(target.id).columns
            if column.is_active and column.column_kind != "calculated"
        }
        target_table = self.editor._physical_table(target)
        missing = spec.columns - (registered & set(target_table.c.keys()))
        if missing:
            raise FormulaError("集計する表に列がありません: " + ", ".join(sorted(missing)))
        if spec.sum_column and _type_family(target_table.c[spec.sum_column]) != "number":
            raise FormulaError(f"合計できるのは数値の列だけです: {spec.sum_column}")
        for column, node in spec.conditions:
            if node[0] == "reference":
                if _type_family(target_table.c[column]) != _type_family(table.c[node[1]]):
                    raise FormulaError(f"条件の列と比べる列の種類が異なります: {column}, {node[1]}")
                continue
            try:
                if node[1] in (None, ""):
                    raise ValueError
                self.editor._coerce(target_table.c[column], node[1])
            except ValueError as exc:
                raise FormulaError(f"条件の値が、列の種類に合っていません: {column}") from exc

    def prepare(self, table_id: int, form: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
        """送信内容を保存用の値にする。選択肢から作った場合は、条件式と文面を組み立てる。"""
        data = self.normalize(form)
        kind = str(form.get("kind") or "formula")
        if kind != "formula":
            expression, sentence, errors = self._build(table_id, data, form)
            if errors:
                return data, errors
            data["expression"] = expression
            data["name"] = data.get("name") or sentence[:255]
            data["message"] = data.get("message") or f"{sentence[:240]}にしてください。"
        return data, self.validate(table_id, data)

    def _build(
        self, table_id: int, data: dict[str, Any], form: dict[str, Any]
    ) -> tuple[str, str, dict[str, str]]:
        managed = self.editor._managed_table(table_id)
        table = self.editor._physical_table(managed)
        names = {
            column.physical_column_name: column
            for column in managed.columns
            if column.is_active
            and column.column_kind != "calculated"
            and column.physical_column_name in table.c
        }
        target = next((column for column in names.values() if column.id == data["target_column_id"]), None)
        if target is None:
            return "", "", {"target_column_id": "制限する列を選んでください。"}
        if form.get("kind") == "calculate":
            return self._build_calculation(managed, table, names, target.physical_column_name, form)
        choice = rule_builder.choice_from_form(form, target.physical_column_name)
        family = _type_family(table.c[choice.target])
        errors: dict[str, str] = {}
        if choice.kind not in rule_builder.KINDS:
            return "", "", {"kind": "制限の方法を選んでください。"}
        if choice.kind == "range":
            if family not in {"number", "date"} and (choice.minimum or choice.maximum):
                errors["min"] = "範囲を決められるのは、数値か日付の列だけです。"
            for name, value in (("min", choice.minimum), ("max", choice.maximum)):
                if value and not errors and not rule_builder.valid_literal(value, family):
                    errors[name] = "数値を入力してください。" if family == "number" else "日付を入力してください。"
            if not errors and not (choice.minimum or choice.maximum or choice.required):
                errors["min"] = "下限か上限を入力するか、「空欄も許さない」を選んでください。"
            if not errors and choice.minimum and choice.maximum:
                convert = Decimal if family == "number" else str
                if convert(choice.minimum) > convert(choice.maximum):
                    errors["max"] = "上限は下限以上にしてください。"
        else:
            if choice.kind == "compare":
                if choice.other not in names:
                    errors["other_column"] = "比べる列を選んでください。"
                elif choice.other == choice.target:
                    errors["other_column"] = "制限する列とは別の列を選んでください。"
                elif _type_family(table.c[choice.other]) != family:
                    errors["other_column"] = "同じ種類（数値同士、日付同士など）の列を選んでください。"
            else:
                errors.update(self._lookup_choice_errors(managed, names, choice, family))
            if choice.operator not in rule_builder.OPERATORS:
                errors["operator"] = "比べ方を選んでください。"
            elif family not in {"number", "date"} and choice.operator not in {"=", "!="}:
                errors["operator"] = "この列は、同じか異なるかだけを比べられます。"
            if choice.calculation:
                if family != "number" or choice.calculation not in rule_builder.CALCULATIONS:
                    errors["calc_value"] = "計算できるのは数値の列だけです。"
                elif not rule_builder.valid_literal(choice.calculation_value, "number"):
                    errors["calc_value"] = "計算に使う数を入力してください。"
                elif choice.calculation == "/" and Decimal(choice.calculation_value) == 0:
                    errors["calc_value"] = "0では割れません。"
        if errors:
            return "", "", errors
        labels = self._labels(managed, [choice])
        return (
            rule_builder.build_expression(choice),
            rule_builder.describe(choice, labels, family),
            {},
        )

    def _build_calculation(self, managed, table, names, target, form) -> tuple[str, str, dict[str, str]]:
        choice = rule_builder.calculation_from_form(form, target)
        errors: dict[str, str] = {}
        if form.get("calc_mode") == "text":
            error = self._calculation_formula_error(choice.formula)
            if error:
                errors["calc_formula"] = error
        else:
            if not choice.terms:
                errors["terms"] = "計算に使う値を追加してください。"
            elif len(choice.terms) > rule_builder.MAX_TERMS:
                errors["terms"] = f"計算に使う値は{rule_builder.MAX_TERMS}個までです。"
            for index, (operator, term) in enumerate(choice.terms, 1):
                error = self._term_error(managed, table, names, term)
                if not error and index > 1 and operator not in rule_builder.CALCULATIONS:
                    error = "計算の種類を選んでください。"
                if not error and operator == "/" and term.kind == "number" and Decimal(term.value) == 0:
                    error = "0では割れません。"
                if error and "terms" not in errors:
                    errors["terms"] = f"{index}番目: {error}"
        for name, term in (("limit_min", choice.minimum), ("limit_max", choice.maximum)):
            error = term and self._term_error(managed, table, names, term)
            if error:
                errors[name] = error
        if not errors:
            if choice.minimum is None and choice.maximum is None:
                errors["limit_min"] = "下限か上限を指定してください。"
            elif (
                choice.minimum and choice.maximum
                and choice.minimum.kind == choice.maximum.kind == "number"
                and Decimal(choice.minimum.value) > Decimal(choice.maximum.value)
            ):
                errors["limit_max"] = "上限は下限以上にしてください。"
        if not errors:
            tree = rule_builder.calculation_tree(choice)
            if target not in rule_builder.used_columns(tree, own_table_names(managed)):
                errors["target_column_id"] = "計算に使っている列から選んでください（この列にエラーを表示します）。"
        if errors:
            return "", "", errors
        labels = self._labels(managed, [choice])
        return (
            rule_builder.build_calculation(choice),
            rule_builder.describe(choice, labels, "number"),
            {},
        )

    @staticmethod
    def _calculation_formula_error(source: str) -> str | None:
        try:
            tree = parse_formula(source).tree
            lookup_specs(source)
            aggregate_specs(source)
            asof_specs(source)
        except FormulaError as exc:
            return str(exc)
        if is_condition(parse_formula(source)):
            return "計算式だけを書いてください。範囲は下の欄で指定します。"
        if not rule_builder.value_nodes(tree):
            return "列を使った計算式を書いてください。"
        return None

    def _term_error(self, managed, table, names, term: rule_builder.Term) -> str | None:
        if term.kind == "number":
            return None if rule_builder.valid_literal(term.value, "number") else "数値を入力してください。"
        if term.kind == "column":
            if term.value not in names:
                return "列を選んでください。"
            return None if _type_family(table.c[term.value]) == "number" else "数値の列を選んでください。"
        if term.kind == "lookup":
            choice = rule_builder.RuleChoice(
                "lookup", "", lookup_table=term.table, lookup_key=term.key,
                lookup_reference=term.reference, lookup_result=term.result,
            )
            errors = self._lookup_choice_errors(managed, names, choice, "number")
            if "lookup_result" in errors and term.result:
                return "別の表の、数値の列を選んでください。"
            return next(iter(errors.values()), None)
        if term.kind in {"sum", "count"}:
            return self._aggregate_term_error(managed, names, term)
        if term.kind == "asof":
            return self._asof_term_error(managed, table, names, term)
        return "計算に使う値を選んでください。"

    def _asof_term_error(self, managed, table, names, term: rule_builder.Term) -> str | None:
        target = resolve_managed_table(self.db, term.table, managed.schema_name)
        setting = self.db.get(ManagedTablePeriod, target.id) if target else None
        if setting is None:
            return "適用期間を設定した表を選んでください。"
        target_table = self.editor._physical_table(target)
        registered = {
            column.physical_column_name
            for column in self.editor._managed_table(target.id).columns
            if column.is_active and column.column_kind != "calculated"
        } & set(target_table.c.keys())
        if term.result not in registered:
            return "使う値の列を選んでください。"
        if _type_family(target_table.c[term.result]) != "number":
            return "別の表の、数値の列を選んでください。"
        if term.basis not in names or _type_family(table.c[term.basis]) != "date":
            return "いつの値かを決める、日付の列を選んでください。"
        if sorted(column for column, _, _ in term.conditions) != sorted(setting.key_columns):
            return "版を区別する列を、すべて指定してください。"
        for column, kind, value in term.conditions:
            if kind == "column" and value not in names:
                return "版を区別する列と比べる、この表の列を選んでください。"
            if kind not in {"column", "value"} or not value:
                return "版を区別する列の値を指定してください。"
        return None

    def _aggregate_term_error(self, managed, names, term: rule_builder.Term) -> str | None:
        target = resolve_managed_table(self.db, term.table, managed.schema_name)
        if target is None:
            return "集計する表を選んでください。"
        target_names = {
            column.physical_column_name
            for column in self.editor._managed_table(target.id).columns
            if column.is_active and column.column_kind != "calculated"
        }
        if term.kind == "sum" and term.result not in target_names:
            return "合計する列を選んでください。"
        if len(term.conditions) > MAX_AGGREGATE_CONDITIONS:
            return f"条件は{MAX_AGGREGATE_CONDITIONS}個までです。"
        for column, kind, value in term.conditions:
            if column not in target_names:
                return "条件の列を選んでください。"
            if kind == "column" and value not in names:
                return "条件で比べる、この表の列を選んでください。"
            if kind not in {"column", "value"} or not value:
                return "条件の値を指定してください。"
        return None

    def _lookup_choice_errors(self, managed, names, choice, family) -> dict[str, str]:
        errors = {}
        if choice.lookup_reference not in names:
            errors["lookup_reference"] = "別の表を探すための列を選んでください。"
        target = resolve_managed_table(self.db, choice.lookup_table, managed.schema_name)
        if target is None:
            return errors | {"lookup_table": "別の表を選んでください。"}
        target_table = self.editor._physical_table(target)
        registered = {
            column.physical_column_name
            for column in self.editor._managed_table(target.id).columns
            if column.is_active and column.column_kind != "calculated"
        } & set(target_table.c.keys())
        if choice.lookup_key not in registered:
            errors["lookup_key"] = "別の表で探す列を選んでください。"
        if choice.lookup_result not in registered:
            errors["lookup_result"] = "比べる値の列を選んでください。"
        elif _type_family(target_table.c[choice.lookup_result]) != family:
            errors["lookup_result"] = "制限する列と同じ種類の列を選んでください。"
        if choice.lookup_basis:
            setting = self.db.get(ManagedTablePeriod, target.id)
            if choice.lookup_basis not in names or _metadata_family(names[choice.lookup_basis].data_type) != "date":
                errors["lookup_basis"] = "日付の列を選んでください。"
            elif setting is None:
                errors["lookup_table"] = "適用期間を設定した表を選んでください。"
            elif setting.key_columns != [choice.lookup_key]:
                errors["lookup_key"] = "適用期間の設定の、版を区別する列を選んでください。複数ある場合は「計算結果の範囲を決める」か「式を書く」を使います。"
        return errors

    def _labels(self, managed: ManagedTable, choices: list[rule_builder.RuleChoice]) -> rule_builder.Labels:
        labels = rule_builder.Labels(
            columns={column.physical_column_name: column.logical_column_name for column in managed.columns}
        )
        for name in set().union(*(rule_builder.referenced_tables(choice) for choice in choices)):
            target = resolve_managed_table(self.db, name, managed.schema_name)
            if target is None:
                continue
            labels.tables[name] = target.logical_table_name
            labels.table_columns.update(
                {(name, column.physical_column_name): column.logical_column_name for column in target.columns}
            )
        return labels

    def sentences(self, table: ManagedTable, rules: list[InputRule]) -> dict[int, str]:
        """選択肢で表せるルールの説明文。"""
        columns = {column.id: column for column in table.columns}
        choices = {}
        for rule in rules:
            target = columns.get(rule.target_column_id)
            choice = target and rule_builder.parse_choice(
                rule.expression, target.physical_column_name, own_table_names(table)
            )
            if choice:
                choices[rule.id] = (choice, _metadata_family(target.data_type))
        labels = self._labels(table, [choice for choice, _ in choices.values()])
        return {
            rule_id: rule_builder.describe(choice, labels, family)
            for rule_id, (choice, family) in choices.items()
        }

    def open_counts(self, rules: list[InputRule]) -> dict[int, int]:
        ids = [rule.id for rule in rules if rule.status == "active"]
        return dict(
            self.db.execute(
                select(InputRuleViolation.rule_id, func.count())
                .where(InputRuleViolation.rule_id.in_(ids), InputRuleViolation.resolved_at.is_(None))
                .group_by(InputRuleViolation.rule_id)
            ).all()
        )

    def edit_form(self, row: InputRule) -> dict[str, Any]:
        table = self.db.get(ManagedTable, row.table_id)
        target = next((column for column in table.columns if column.id == row.target_column_id), None)
        choice = target and rule_builder.parse_choice(
            row.expression, target.physical_column_name, own_table_names(table)
        )
        return {field.name: getattr(row, field.name) for field in RULE_FIELDS} | {
            "id": row.id,
            "version": row.version,
            "builder": rule_builder.form_values(choice) if choice else {"kind": "formula"},
        }

    def submitted_form(self, form: dict[str, Any], row_id: int | str) -> dict[str, Any]:
        """エラー時に、入力された内容と送信されたversionのまま再表示する。"""
        return self.normalize(form) | {
            "id": row_id,
            "version": form.get("version"),
            "builder": {**form, "kind": form.get("kind") or "formula"} | rule_builder.submitted_calculation(form),
        }

    def builder_options(self, table: ManagedTable) -> dict[str, Any]:
        """ルール作成画面の選択肢。"""
        def columns(owner: ManagedTable):
            return sorted(
                (c for c in owner.columns if c.is_active and c.column_kind != "calculated"),
                key=lambda c: (c.sort_order is None, c.sort_order or 0, c.id),
            )

        def table_name(owner: ManagedTable) -> str:
            same_schema = owner.schema_name == table.schema_name
            return owner.physical_table_name if same_schema else f"{owner.schema_name}.{owner.physical_table_name}"

        tables = self.db.scalars(
            select(ManagedTable)
            .options(selectinload(ManagedTable.columns))
            .where(ManagedTable.is_active.is_(True))
            .order_by(ManagedTable.logical_table_name)
        ).all()
        names = {table_name(owner) for owner in tables}
        periods = {row.table_id: row for row in self.db.scalars(select(ManagedTablePeriod))}

        def foreign_table(column, schema_name: str = table.schema_name) -> str:
            if not column.is_foreign_key or not column.foreign_table_name:
                return ""
            owner = resolve_managed_table(self.db, column.foreign_table_name, schema_name)
            return table_name(owner) if owner and table_name(owner) in names else ""

        return {
            "own_table": table_name(table),
            "columns": [
                {
                    "id": column.id,
                    "name": column.physical_column_name,
                    "label": column.logical_column_name,
                    "family": _metadata_family(column.data_type),
                    "foreign_table": foreign_table(column),
                    "foreign_column": column.foreign_column_name or "",
                }
                for column in columns(table)
            ],
            "tables": [
                {
                    "name": table_name(owner),
                    "label": owner.logical_table_name,
                    # 適用期間を設定した表の、版を区別する列。
                    "period_keys": periods[owner.id].key_columns if owner.id in periods else [],
                    "columns": [
                        {
                            "name": column.physical_column_name,
                            "label": column.logical_column_name,
                            "family": _metadata_family(column.data_type),
                            "unique": column.is_unique or column.is_primary_key,
                            "foreign_table": foreign_table(column, owner.schema_name),
                            "foreign_column": column.foreign_column_name or "",
                        }
                        for column in columns(owner)
                    ],
                }
                for owner in tables
            ],
        }

    def create(self, user: User, table_id: int, form: dict[str, Any]):
        self.ensure_can_edit(user)
        data, errors = self.prepare(table_id, form)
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
        data, errors = self.prepare(row.table_id, form)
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
        if status == "active":
            self.db.flush()
            self.run_check(row, "activation")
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
        """全行を検査する。有効なルールなら、違反一覧にも反映する。"""
        self.ensure_can_edit(user)
        if row.status != "active":
            return self._scan(row)[0]
        result = self.run_check(row, "recheck")
        self.db.commit()
        return result

    def run_check(self, row: InputRule, cause: str) -> RuleCheckResult:
        """全行を検査し、違反一覧に反映する。コミットは呼び出し側で行う。"""
        started = utcnow()
        result, found = self._scan(row)
        self.editor.record_violations(row.id, row.table_id, found, cause, started)
        truncated = result.violations > len(found)
        if not truncated:
            # 今回見つからなかったものは、直っている。検査中に新しく記録されたものは残す。
            self.db.execute(
                update(InputRuleViolation)
                .where(
                    InputRuleViolation.rule_id == row.id,
                    InputRuleViolation.resolved_at.is_(None),
                    InputRuleViolation.last_seen_at < started,
                )
                .values(resolved_at=utcnow())
                .execution_options(synchronize_session=False)
            )
        note = f"違反が多いため、{len(found)}件までを一覧に表示しています。" if truncated else None
        self._save_check(row.id, started, result.checked, result.violations, note)
        return result

    def record_check_failure(self, rule_id: int, note: str) -> None:
        self._save_check(rule_id, utcnow(), None, None, f"検査できませんでした: {note}")

    def _save_check(self, rule_id, checked_at, checked_rows, violation_count, note) -> None:
        values = {
            "checked_at": checked_at, "checked_rows": checked_rows,
            "violation_count": violation_count, "note": note,
        }
        stmt = self.editor._insert(InputRuleCheck).values(rule_id=rule_id, **values)
        self.db.execute(stmt.on_conflict_do_update(index_elements=["rule_id"], set_=values))

    def _scan(self, row: InputRule) -> tuple[RuleCheckResult, list[tuple[dict[str, Any], str | None]]]:
        managed, table, _, pk_names = self.editor.describe(row.table_id)
        rule = compile_rule(row, managed)
        references = (rule.formula.references if rule.formula else frozenset()) | rule.triggers
        names = list(dict.fromkeys([*pk_names, *sorted(references & set(table.c.keys()))]))
        stmt = select(*(table.c[name] for name in names)).order_by(*(table.c[name] for name in pk_names))
        checked = violations = 0
        totals: dict = {}
        samples: list[str] = []
        found: list[tuple[dict[str, Any], str | None]] = []
        stream = self.db.execute(stmt.execution_options(yield_per=CHECK_BATCH_SIZE))
        for batch in stream.mappings().partitions():
            rows = [(dict(item), None) for item in batch]
            checked += len(rows)
            judged = self.editor._rule_violations(managed, [rule], rows, lock=False, totals_cache=totals)
            for (values, _), errors in zip(rows, judged, strict=True):
                if not errors:
                    continue
                violations += 1
                if len(found) >= MAX_RECORDED_VIOLATIONS:
                    continue
                result = self.editor.calculation_result(managed, rule, values, totals)
                found.append((self.editor._row_key(values, pk_names), result))
                if len(samples) < CHECK_SAMPLE_SIZE:
                    sample = ", ".join(f"{name}={values[name]}" for name in pk_names)
                    samples.append(sample if result is None else f"{sample}（計算結果: {result}）")
        return RuleCheckResult(row, checked, violations, samples), found
