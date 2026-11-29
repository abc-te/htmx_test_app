from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.input_rule import InputRule
from app.models.managed_table import ManagedTable
from app.models.user import User
from app.services.formula_engine import (
    Formula,
    FormulaError,
    LookupSpec,
    check_condition,
    evaluate_formula,
    format_value,
    lookup_specs,
    parse_formula,
)
from app.services.rule_builder import CalculationChoice, calculation_tree, parse_choice

LOOKUP_CHUNK_SIZE = 1000


@dataclass(frozen=True)
class CompiledRule:
    name: str
    message: str
    target: str
    formula: Formula | None
    lookups: tuple[LookupSpec, ...]
    # 「計算結果の範囲」のルールなら、計算部分の式。違反時に計算結果を示すために使う。
    calculation: Formula | None = None

    def applies_to(self, changed: set[str] | None) -> bool:
        # changedがNoneなら新規行。式を解析できないルールは安全側に倒して常に判定する。
        return changed is None or self.formula is None or bool(self.formula.references & changed)


def resolve_managed_table(db: Session, name: str, default_schema: str) -> ManagedTable | None:
    """式に書かれたテーブル名を管理対象から一意に特定する。曖昧な場合はNone。"""
    schema, _, physical_name = name.rpartition(".")
    candidates = db.scalars(
        select(ManagedTable).where(
            ManagedTable.physical_table_name == physical_name,
            ManagedTable.is_active.is_(True),
        )
    ).all()
    matched = [row for row in candidates if row.schema_name == (schema or default_schema)]
    if schema or matched:
        candidates = matched
    return candidates[0] if len(candidates) == 1 else None


def compile_rule(rule: InputRule, managed: ManagedTable) -> CompiledRule:
    target = next(
        (column.physical_column_name for column in managed.columns if column.id == rule.target_column_id),
        "",
    )
    try:
        formula = parse_formula(rule.expression)
        specs = lookup_specs(formula)
    except FormulaError:
        formula, specs = None, ()
    choice = parse_choice(rule.expression, target)
    calculation = None
    if isinstance(choice, CalculationChoice):
        calculation = Formula(calculation_tree(choice), frozenset())
    return CompiledRule(rule.name, rule.message, target, formula, specs, calculation)


class DataEditorRulesMixin:
    def _active_rules(self, managed: ManagedTable) -> list[CompiledRule]:
        rules = self.db.scalars(
            select(InputRule)
            .where(InputRule.table_id == managed.id, InputRule.status == "active")
            .order_by(InputRule.id)
        ).all()
        return [compile_rule(rule, managed) for rule in rules]

    def _rule_violations(
        self,
        managed: ManagedTable,
        rules: list[CompiledRule],
        rows: list[tuple[dict[str, Any], set[str] | None]],
        lock: bool = True,
        user: User | None = None,
    ) -> list[dict[str, str]]:
        """行ごとに {対象列: エラー文} を返す。rowsは（行の値, 変更された列）。

        userを渡すと、計算に使う値をすべて見られる場合に限り、計算結果をエラー文に添える。
        lockを指定すると、参照行を共有ロックし、判定からコミットまでの間に変えられないようにする。
        """
        lookup = self._rule_lookup(managed, rules, rows, lock)
        revealed = {rule for rule in rules if user is not None and self._can_reveal(managed, rule, user)}
        result = []
        for values, changed in rows:
            errors: dict[str, str] = {}
            for rule in rules:
                if not rule.applies_to(changed):
                    continue
                message = rule.message
                try:
                    if rule.formula is None:
                        raise FormulaError("数式を解析できません。")
                    if check_condition(rule.formula, values, lookup):
                        continue
                    if rule in revealed:
                        value = format_value(evaluate_formula(rule.calculation, values, lookup))
                        message += f"（計算結果: {value}）"
                except FormulaError:
                    message += "（式を評価できません）"
                if rule.target in errors:
                    message = f"{errors[rule.target]} {message}"
                errors[rule.target] = message
            result.append(errors)
        return result

    def _can_reveal(self, managed: ManagedTable, rule: CompiledRule, user: User) -> bool:
        if rule.calculation is None or rule.formula is None:
            return False
        if not self._can_read(user, managed, *rule.formula.references):
            return False
        for spec in rule.lookups:
            target = resolve_managed_table(self.db, spec.table_name, managed.schema_name)
            if target is None or not self._can_read(user, target, spec.key_column, spec.result_column):
                return False
        return True

    def calculation_result(
        self, managed: ManagedTable, rule: CompiledRule, values: dict[str, Any]
    ) -> str | None:
        """検査結果に示す計算結果（管理者向け）。"""
        if rule.calculation is None:
            return None
        lookup = self._rule_lookup(managed, [rule], [(values, None)], lock=False)
        try:
            return format_value(evaluate_formula(rule.calculation, values, lookup))
        except FormulaError:
            return None

    def _rule_lookup(self, managed, rules, rows, lock):
        wanted: dict[tuple[str, str, str], set[Any]] = {}
        for rule in rules:
            for spec in rule.lookups:
                keys = wanted.setdefault(
                    (spec.table_name, spec.key_column, spec.result_column), set()
                )
                keys.update(
                    values.get(spec.local_reference)
                    for values, changed in rows
                    if rule.applies_to(changed)
                    and values.get(spec.local_reference) not in (None, "")
                )
        cache: dict[tuple[str, str, str], dict[Any, Any] | None] = {}
        for (table_name, key_column, result_column), keys in sorted(wanted.items(), key=lambda item: item[0]):
            target = resolve_managed_table(self.db, table_name, managed.schema_name)
            table = self._physical_table(target) if target is not None else None
            if table is None or key_column not in table.c or result_column not in table.c:
                cache[(table_name, key_column, result_column)] = None
                continue
            mapping: dict[Any, Any] = {}
            # ロックの順序をそろえ、デッドロックを起こりにくくする。
            ordered = sorted(keys, key=str)
            for start in range(0, len(ordered), LOOKUP_CHUNK_SIZE):
                stmt = select(table.c[key_column], table.c[result_column]).where(
                    table.c[key_column].in_(ordered[start:start + LOOKUP_CHUNK_SIZE])
                )
                if lock:
                    stmt = stmt.order_by(table.c[key_column]).with_for_update(read=True)
                found = self.db.execute(stmt)
                mapping.update((row[0], row[1]) for row in found)
            cache[(table_name, key_column, result_column)] = mapping

        def resolve(table_name: str, key_column: str, value: Any, result_column: str):
            mapping = cache.get((table_name, key_column, result_column))
            if mapping is None:
                raise FormulaError("参照先を特定できません。")
            return mapping.get(value)

        return resolve
