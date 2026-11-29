from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, text, tuple_
from sqlalchemy.orm import Session

from app.models.input_rule import InputRule
from app.models.managed_table import ManagedTable
from app.models.user import User
from app.services.formula_engine import (
    AggregateSpec,
    AsOfSpec,
    Formula,
    FormulaError,
    LookupSpec,
    aggregate_specs,
    asof_specs,
    check_condition,
    evaluate_formula,
    format_value,
    group_key,
    is_blank,
    lookup_specs,
    parse_formula,
)
from app.services.rule_builder import CalculationChoice, calculation_tree, parse_choice

LOOKUP_CHUNK_SIZE = 1000
AGGREGATE_CHUNK_SIZE = 200


@dataclass(frozen=True)
class CompiledRule:
    name: str
    message: str
    target: str
    formula: Formula | None
    lookups: tuple[LookupSpec, ...]
    # 「計算結果の範囲」のルールなら、計算部分の式。違反時に計算結果を示すために使う。
    calculation: Formula | None = None
    aggregates: tuple[AggregateSpec, ...] = ()
    # 変更されたときに判定する列。同じ表を集計する場合は、集計に使う列も含む。
    triggers: frozenset[str] = frozenset()
    id: int = 0
    periods: tuple[AsOfSpec, ...] = ()

    def applies_to(self, changed: set[str] | None) -> bool:
        # changedがNoneなら新規行。式を解析できないルールは安全側に倒して常に判定する。
        return changed is None or self.formula is None or bool(self.triggers & changed)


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


def own_table_names(managed: ManagedTable) -> frozenset[str]:
    """式の中で、その表自身を指す名前。"""
    return frozenset({managed.physical_table_name, f"{managed.schema_name}.{managed.physical_table_name}"})


def compile_rule(rule: InputRule, managed: ManagedTable) -> CompiledRule:
    target = next(
        (column.physical_column_name for column in managed.columns if column.id == rule.target_column_id),
        "",
    )
    try:
        formula = parse_formula(rule.expression)
        specs = lookup_specs(formula)
        aggregates = aggregate_specs(formula)
        periods = asof_specs(formula)
    except FormulaError:
        formula, specs, aggregates, periods = None, (), (), ()
    own = own_table_names(managed)
    triggers = set(formula.references) if formula else set()
    for spec in aggregates:
        if spec.table_name in own:
            triggers |= spec.columns
    choice = parse_choice(rule.expression, target, own)
    calculation = None
    if isinstance(choice, CalculationChoice):
        calculation = Formula(calculation_tree(choice), frozenset())
    return CompiledRule(
        rule.name, rule.message, target, formula, specs, calculation, aggregates, frozenset(triggers), rule.id,
        periods,
    )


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
        pending: list[tuple[dict[str, Any] | None, dict[str, Any]]] | None = None,
        totals_cache: dict[AggregateSpec, dict | None] | None = None,
    ) -> list[dict[str, str]]:
        """行ごとに {対象列: エラー文} を返す。rowsは（行の値, 変更された列）。

        userを渡すと、計算に使う値をすべて見られる場合に限り、計算結果をエラー文に添える。
        lockを指定すると、参照行を共有ロックし、集計の単位ごとに順番待ちにする。判定からコミットまでの間に
        変えられないようにするため。pendingは、まだ保存していない行の（変更前, 変更後）。
        totals_cacheを渡すと、表全体の集計を1回だけ行って使い回す（全行の検査用）。
        """
        lookup = self._rule_lookup(managed, rules, rows, lock)
        aggregate = self._rule_aggregate(managed, rules, rows, lock, pending or [], totals_cache)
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
                    if check_condition(rule.formula, values, lookup, aggregate):
                        continue
                    if rule in revealed:
                        value = format_value(
                            evaluate_formula(rule.calculation, values, lookup, aggregate)
                        )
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
        for spec in rule.aggregates:
            target = resolve_managed_table(self.db, spec.table_name, managed.schema_name)
            if target is None or not self._can_read(user, target, *spec.columns):
                return False
        for spec in rule.periods:
            target, columns = self._period_columns(managed, spec)
            if target is None or not self._can_read(user, target, *columns):
                return False
        return True

    def calculation_result(
        self, managed: ManagedTable, rule: CompiledRule, values: dict[str, Any],
        totals_cache: dict[AggregateSpec, dict | None] | None = None,
    ) -> str | None:
        """検査結果に示す計算結果（管理者向け）。"""
        if rule.calculation is None:
            return None
        rows = [(values, None)]
        lookup = self._rule_lookup(managed, [rule], rows, lock=False)
        aggregate = self._rule_aggregate(managed, [rule], rows, False, [], totals_cache)
        try:
            return format_value(evaluate_formula(rule.calculation, values, lookup, aggregate))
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

        return self._as_of_resolver(resolve, self._rule_versions(managed, rules, rows, lock))

    def _rule_aggregate(self, managed, rules, rows, lock, pending, totals_cache=None):
        wanted: dict[AggregateSpec, dict[tuple[str, ...], tuple[Any, ...]]] = {}
        for rule in rules:
            for spec in rule.aggregates:
                groups = wanted.setdefault(spec, {})
                for values, changed in rows:
                    if rule.applies_to(changed):
                        key = tuple(values.get(name) for name in spec.references)
                        if not any(is_blank(value) for value in key):
                            groups[group_key(key)] = key
        if lock:
            self._lock_groups(managed, wanted)
        cache: dict[AggregateSpec, dict[tuple[str, ...], Any] | None] = {}
        for spec, groups in wanted.items():
            if totals_cache is not None and spec in totals_cache:
                cache[spec] = totals_cache[spec]
                continue
            target = resolve_managed_table(self.db, spec.table_name, managed.schema_name)
            table = self._physical_table(target) if target is not None else None
            if table is None or not spec.columns <= set(table.c.keys()):
                cache[spec] = None
                continue
            totals = self._aggregate_totals(table, spec, None if totals_cache is not None else groups)
            if target.id == managed.id:
                self._apply_pending(table, spec, groups, totals, pending)
            cache[spec] = totals
        if totals_cache is not None:
            totals_cache.update(cache)

        def resolve(spec: AggregateSpec, values: dict[str, Any]):
            totals = cache.get(spec)
            if totals is None:
                raise FormulaError("集計する表を特定できません。")
            key = [values.get(name) for name in spec.references]
            if any(is_blank(value) for value in key):
                return None
            return totals.get(group_key(key), Decimal(0))

        return resolve

    def _lock_groups(self, managed, wanted) -> None:
        """同じ集計単位の判定を、コミットまで順番待ちにする。

        同時に登録された行を互いに見落として、合計の上限を超えることを防ぐ。
        """
        if self.db.get_bind().dialect.name != "postgresql":
            return
        keys = set()
        for spec, groups in wanted.items():
            target = resolve_managed_table(self.db, spec.table_name, managed.schema_name)
            if target is None:
                continue
            for values in groups.values():
                remaining = iter(values)
                conditions = sorted(
                    (column, group_key([next(remaining) if node[0] == "reference" else node[1]])[0])
                    for column, node in spec.conditions
                )
                digest = hashlib.sha256(json.dumps([target.id, conditions]).encode()).digest()
                keys.add(int.from_bytes(digest[:8], "big", signed=True))
        # 取得する順序をそろえ、デッドロックを起こりにくくする。
        for key in sorted(keys):
            self.db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})

    def _aggregate_totals(self, table, spec, groups) -> dict[tuple[str, ...], Any]:
        value = func.count() if spec.function == "COUNTIFS" else func.sum(table.c[spec.sum_column])
        fixed = [
            table.c[column] == self._coerce(table.c[column], node[1])
            for column, node in spec.conditions
            if node[0] == "literal"
        ]
        columns = [table.c[column] for column, node in spec.conditions if node[0] == "reference"]
        if not columns:
            total = self.db.scalar(select(value).select_from(table).where(*fixed))
            return {(): total or Decimal(0)} if groups or groups is None else {}
        totals: dict[tuple[str, ...], Any] = {}
        if groups is None:
            stmt = select(*columns, value).select_from(table).where(*fixed).group_by(*columns)
            return {group_key(row[:-1]): row[-1] or Decimal(0) for row in self.db.execute(stmt)}
        ordered = [groups[key] for key in sorted(groups)]
        for start in range(0, len(ordered), AGGREGATE_CHUNK_SIZE):
            chunk = ordered[start:start + AGGREGATE_CHUNK_SIZE]
            matches = (
                columns[0].in_([key[0] for key in chunk]) if len(columns) == 1 else tuple_(*columns).in_(chunk)
            )
            stmt = select(*columns, value).select_from(table).where(matches, *fixed).group_by(*columns)
            for row in self.db.execute(stmt):
                totals[group_key(row[:-1])] = row[-1] or Decimal(0)
        return totals

    def _group_of(self, table, spec, row) -> list[Any] | None:
        """行が属する集計単位。集計の対象でなければNone。"""
        if row is None:
            return None
        key = []
        for column, node in spec.conditions:
            if node[0] == "reference":
                key.append(row.get(column))
            elif group_key([row.get(column)]) != group_key([self._coerce(table.c[column], node[1])]):
                return None
        return key

    def _apply_pending(self, table, spec, groups, totals, pending) -> None:
        """保存前の判定で、入力中の行を集計に反映する。"""
        def contribution(row):
            key = self._group_of(table, spec, row)
            if key is None:
                return None, 0
            if spec.function == "COUNTIFS":
                return group_key(key), 1
            return group_key(key), row.get(spec.sum_column) or 0

        for before, after in pending:
            for row, sign in ((before, -1), (after, 1)):
                key, amount = contribution(row)
                if key in groups:
                    totals[key] = Decimal(str(totals.get(key, 0))) + sign * Decimal(str(amount))
