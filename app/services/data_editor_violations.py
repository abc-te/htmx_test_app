from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Table, case, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import selectinload

from app.models.input_rule import InputRule
from app.models.input_rule_violation import InputRuleCheck, InputRuleViolation
from app.models.managed_table import ManagedTable
from app.services.data_editor_rules import CompiledRule, compile_rule, resolve_managed_table
from app.services.formula_engine import group_key, is_blank

# 参照先の変更で、その場で判定する行数の上限。超えるルールは後で全行を検査する。
IMMEDIATE_ROW_LIMIT = 1000
IMMEDIATE_KEY_LIMIT = 5000
WRITE_CHUNK_SIZE = 500

Change = tuple[dict[str, Any] | None, dict[str, Any]]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def row_key_hash(key: dict[str, Any]) -> str:
    source = json.dumps(key, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(source.encode()).hexdigest()


class DataEditorViolationsMixin:
    def _row_key(self, row, pk_names: list[str]) -> dict[str, Any]:
        return {name: self._json_value(row[name]) for name in pk_names}

    def track_violations(
        self, managed: ManagedTable, table: Table, pk_names: list[str], changes: list[Change]
    ) -> None:
        """保存した行の違反を解消し、その変更の影響を受ける行の違反を記録する。コミット前に呼ぶ。"""
        for rule in self._active_rules(managed):
            hashes = [
                row_key_hash(self._row_key(after, pk_names))
                for before, after in changes
                if rule.applies_to(None if before is None else self._changed_names(before, after))
            ]
            # 保存できた行は、判定したルールをすべて満たしている。
            self.resolve_violations(rule.id, hashes)
        for rule, owner in self._dependent_rules(managed):
            self._judge_dependents(rule, owner, managed, table, changes)

    def _dependent_rules(self, managed: ManagedTable) -> list[tuple[CompiledRule, ManagedTable]]:
        rows = self.db.execute(
            select(InputRule, ManagedTable)
            .join(ManagedTable, ManagedTable.id == InputRule.table_id)
            .options(selectinload(ManagedTable.columns))
            .where(
                InputRule.status == "active",
                ManagedTable.is_active.is_(True),
                InputRule.expression.contains(managed.physical_table_name, autoescape=True),
            )
            .order_by(InputRule.id)
        ).all()
        return [(compile_rule(rule, owner), owner) for rule, owner in rows]

    def _judge_dependents(self, rule, owner, managed, table, changes) -> None:
        rows = self._affected_rows(rule, owner, managed, table, changes, lock=True)
        if rows is None:
            self.mark_recheck(rule.id)
            return
        pk_names = [column.name for column in self._physical_table(owner).primary_key.columns]
        judged = self._rule_violations(owner, [rule], [(row, None) for row in rows], lock=False)
        found, passed = [], []
        for row, errors in zip(rows, judged, strict=True):
            key = self._row_key(row, pk_names)
            if errors:
                found.append((key, self.calculation_result(owner, rule, row)))
            else:
                passed.append(row_key_hash(key))
        self.record_violations(rule.id, owner.id, found, "reference_change", utcnow())
        self.resolve_violations(rule.id, passed)

    def _affected_rows(self, rule, owner, managed, table, changes, lock: bool) -> list[dict[str, Any]] | None:
        """変更によって判定が変わりうる行。多すぎる場合はNone。"""
        owner_table = self._physical_table(owner)
        clauses, locks, whole_table = [], {}, False
        for spec in rule.lookups:
            if not self._targets(spec.table_name, owner, managed):
                continue
            keys = {
                row[spec.key_column]
                for before, after in changes
                if self._touches(before, after, {spec.key_column, spec.result_column})
                for row in (before, after)
                if row is not None and not is_blank(row.get(spec.key_column))
            }
            if keys:
                clauses.append((owner_table.c[spec.local_reference].in_(keys), len(keys)))
        for spec in rule.periods:
            if not self._targets(spec.table_name, owner, managed):
                continue
            clause = self._version_clause(owner_table, table, managed, spec, changes, lock)
            if clause is not None:
                clauses.append(clause)
        for spec in rule.aggregates:
            if not self._targets(spec.table_name, owner, managed):
                continue
            groups = {}
            for before, after in changes:
                if self._touches(before, after, spec.columns):
                    for row in (before, after):
                        key = self._group_of(table, spec, row)
                        if key is not None and not any(is_blank(value) for value in key):
                            groups[group_key(key)] = tuple(key)
            if not groups:
                continue
            locks[spec] = groups
            if not spec.references:
                whole_table = True
                continue
            columns = [owner_table.c[name] for name in spec.references]
            values = list(groups.values())
            matches = columns[0].in_([value[0] for value in values]) if len(columns) == 1 else tuple_(*columns).in_(values)
            clauses.append((matches, len(values) * len(columns)))
        if not clauses and not whole_table:
            return []
        if lock:
            # 同じ集計単位を判定している保存と、互いに見落とさないようにする。
            self._lock_groups(owner, locks)
        if sum(size for _, size in clauses) > IMMEDIATE_KEY_LIMIT:
            return None
        pk_names = [column.name for column in owner_table.primary_key.columns]
        needed = {*pk_names, *rule.triggers, *(rule.formula.references if rule.formula else ())}
        stmt = select(*(owner_table.c[name] for name in owner_table.c.keys() if name in needed))
        if not whole_table:
            stmt = stmt.where(or_(*(clause for clause, _ in clauses)))
        rows = [dict(row) for row in self.db.execute(stmt.limit(IMMEDIATE_ROW_LIMIT + 1)).mappings()]
        return None if len(rows) > IMMEDIATE_ROW_LIMIT else rows

    def _targets(self, name: str, owner: ManagedTable, managed: ManagedTable) -> bool:
        target = resolve_managed_table(self.db, name, owner.schema_name)
        return target is not None and target.id == managed.id

    def _touches(self, before, after, columns: set[str]) -> bool:
        return before is None or any(before.get(name) != after.get(name) for name in columns)

    def _insert(self, model):
        dialect = self.db.get_bind().dialect.name
        return (postgresql_insert if dialect == "postgresql" else sqlite_insert)(model)

    def record_violations(
        self, rule_id: int, table_id: int, entries: Iterable[tuple[dict[str, Any], str | None]],
        cause: str, now: datetime,
    ) -> None:
        values = [
            {
                "rule_id": rule_id, "table_id": table_id, "row_key": key, "row_key_hash": row_key_hash(key),
                "result": result, "cause": cause, "detected_at": now, "last_seen_at": now, "resolved_at": None,
            }
            for key, result in entries
        ]
        values.sort(key=lambda item: item["row_key_hash"])
        for start in range(0, len(values), WRITE_CHUNK_SIZE):
            stmt = self._insert(InputRuleViolation).values(values[start:start + WRITE_CHUNK_SIZE])
            reopened = InputRuleViolation.resolved_at.is_not(None)
            # 未解消のものは、最初に見つけた日時と原因を保つ。
            self.db.execute(
                stmt.on_conflict_do_update(
                    index_elements=["rule_id", "row_key_hash"],
                    set_={
                        "detected_at": case((reopened, stmt.excluded.detected_at), else_=InputRuleViolation.detected_at),
                        "cause": case((reopened, stmt.excluded.cause), else_=InputRuleViolation.cause),
                        "result": stmt.excluded.result,
                        "last_seen_at": stmt.excluded.last_seen_at,
                        "resolved_at": None,
                    },
                )
            )

    def resolve_violations(self, rule_id: int, hashes: list[str]) -> None:
        for start in range(0, len(hashes), WRITE_CHUNK_SIZE):
            self.db.execute(
                update(InputRuleViolation)
                .where(
                    InputRuleViolation.rule_id == rule_id,
                    InputRuleViolation.resolved_at.is_(None),
                    InputRuleViolation.row_key_hash.in_(hashes[start:start + WRITE_CHUNK_SIZE]),
                )
                .values(resolved_at=utcnow())
                .execution_options(synchronize_session=False)
            )

    def mark_recheck(self, rule_id: int) -> None:
        now = utcnow()
        stmt = self._insert(InputRuleCheck).values(rule_id=rule_id, marked_at=now)
        self.db.execute(stmt.on_conflict_do_update(index_elements=["rule_id"], set_={"marked_at": now}))

    def open_violations(
        self, managed: ManagedTable, visible: set[str], keys: list[dict[str, Any]]
    ) -> dict[str, dict[str, str]]:
        """行のキー（ハッシュ）ごとの {対象列: エラー文}。見えない列の違反は含めない。"""
        rules = {rule.id: rule for rule in self._active_rules(managed) if rule.target in visible}
        if not rules or not keys:
            return {}
        result: dict[str, dict[str, str]] = {}
        for rule_id, key_hash in self.db.execute(
            select(InputRuleViolation.rule_id, InputRuleViolation.row_key_hash).where(
                InputRuleViolation.rule_id.in_(rules),
                InputRuleViolation.resolved_at.is_(None),
                InputRuleViolation.row_key_hash.in_([row_key_hash(key) for key in keys]),
            )
        ):
            messages = result.setdefault(key_hash, {})
            rule = rules[rule_id]
            messages[rule.target] = " ".join(filter(None, [messages.get(rule.target), rule.message]))
        return result
