from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from sqlalchemy import Table
from sqlalchemy.exc import IntegrityError

from app.models.managed_table import ManagedTable
from app.models.user import User
from app.services.data_editor_csv import RowConflict
from app.services.data_permission_service import DataPermissionService
from app.services.formula_engine import group_key

IMPACT_SAMPLE_SIZE = 3


class DataEditorImpactMixin:
    """保存する前に、他の行が入力ルールに合わなくならないかを調べる。"""

    def has_dependents(self, managed: ManagedTable) -> bool:
        """この表の変更で、判定が変わりうる入力ルールがあるか。"""
        return any(
            self._targets(spec.table_name, owner, managed)
            for rule, owner in self._dependent_rules(managed)
            for spec in (*rule.lookups, *rule.aggregates, *rule.periods)
        )

    def preview_impact(self, table_id: int, items: list[dict[str, Any]], user: User) -> list[dict[str, Any]]:
        """実際に書き込んで判定し、取り消す。保存できない行は、保存したときにエラーを示すため調べない。"""
        managed, table, columns, pk_names = self.describe(table_id)
        permission = DataPermissionService(self.db).get(user, table_id)
        if not DataPermissionService.can_edit(user, permission):
            raise HTTPException(status_code=403, detail="このテーブルを編集する権限がありません。")
        if not self.has_dependents(managed):
            return []
        editable_names = DataPermissionService.editable_names(
            user, permission, [column.physical_column_name for column in columns]
        ) - set(pk_names)
        written = []
        try:
            for line, item in enumerate(items):
                action = {
                    "line": line, "kind": "insert",
                    "values": self._write_values(table, columns, item["values"], editable_names),
                }
                if item["key"] is not None:
                    if set(item["key"]) != set(pk_names):
                        raise HTTPException(status_code=400, detail="主キーが正しくありません。")
                    key = tuple(self._coerce(table.c[name], item["key"][name]) for name in pk_names)
                    before = self._rows_by_key(table, pk_names, [key]).get(key)
                    if before is None:
                        raise HTTPException(status_code=404, detail="対象行が見つかりません。")
                    action |= {"kind": "update", "key": key, "before": before}
                written += self._write_actions(managed, table, pk_names, [action], user)
            refused = self._rule_violations(
                managed,
                self._active_rules(managed),
                [
                    (after, self._changed_names(action["before"], after) if "before" in action else None)
                    for action, after in written
                ],
                lock=False,
            )
        except (HTTPException, IntegrityError, RowConflict, ValueError):
            self.db.rollback()
            return []
        if any(refused):
            self.db.rollback()
            return []
        return self.impact_of(
            managed, table, pk_names, [(action.get("before"), after) for action, after in written], user
        )

    def impact_of(self, managed: ManagedTable, table: Table, pk_names: list[str], changes, user: User) -> list[dict[str, Any]]:
        """書き込んだ変更で、新たに合わなくなる行。調べた後、書き込みを取り消す。"""
        changed_keys = {group_key(after[name] for name in pk_names) for _, after in changes}
        candidates = []
        for rule, owner in self._dependent_rules(managed):
            owner_table = self._physical_table(owner)
            owner_keys = [column.name for column in owner_table.primary_key.columns]
            rows = self._affected_rows(rule, owner, managed, table, changes, lock=False)
            if rows is None:
                candidates.append((rule, owner, owner_table, owner_keys, None))
                continue
            if owner.id == managed.id:
                # 保存する行そのものは、合わなければ保存できない。
                rows = [row for row in rows if group_key(row[name] for name in owner_keys) not in changed_keys]
            judged = self._rule_violations(owner, [rule], [(row, None) for row in rows], lock=False)
            broken = [tuple(row[name] for name in owner_keys) for row, errors in zip(rows, judged, strict=True) if errors]
            if broken:
                candidates.append((rule, owner, owner_table, owner_keys, broken))
        self.db.rollback()

        result, hidden = [], False
        for rule, owner, owner_table, owner_keys, broken in candidates:
            entry = {"table": owner.logical_table_name, "rule": rule.name, "message": rule.message}
            if broken is None:
                entry |= {"too_many": True, "count": None, "samples": []}
            else:
                # 変更の前から合っていない行は、この変更の影響ではない。
                rows = list(self._rows_by_key(owner_table, owner_keys, broken).values())
                judged = self._rule_violations(owner, [rule], [(row, None) for row in rows], lock=False)
                fresh = [row for row, errors in zip(rows, judged, strict=True) if not errors]
                if not fresh:
                    continue
                samples = [
                    ", ".join(str(self._json_value(row[name])) for name in owner_keys)
                    for row in fresh[:IMPACT_SAMPLE_SIZE]
                ]
                entry |= {"too_many": False, "count": len(fresh), "samples": samples}
            if self._can_read(user, owner, rule.target, *owner_keys):
                result.append(entry)
            else:
                hidden = True
        if hidden:
            # 見られない表の名前や件数は示さない。
            result.append({"hidden": True})
        self.db.rollback()
        return result
