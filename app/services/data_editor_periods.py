"""LOOKUPASOF の版の取得、ロック、変更の影響を受ける行の条件。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, and_, select, text, tuple_
from sqlalchemy.orm import Session

from app.models.managed_table import ManagedTable
from app.models.managed_table_period import ManagedTablePeriod
from app.services.formula_engine import AsOfSpec, FormulaError, LookupResolver, group_key, is_blank
from app.services.period_versions import Revision, as_of, to_date

VERSION_CHUNK_SIZE = 500
VERSION_PREVIEW_SIZE = 1000
# 1つの取引で取る勧告ロックの数を抑えるため、版のキーをこの数にまとめる。
LOCK_BUCKETS = 256


def resolve_table(db: Session, name: str, default_schema: str):
    # data_editor_rules がこのモジュールを使うため、呼び出すときに読み込む。
    from app.services.data_editor_rules import resolve_managed_table

    return resolve_managed_table(db, name, default_schema)


def check_asof(db: Session, owner: ManagedTable, spec: AsOfSpec) -> ManagedTable:
    """メタデータから分かる誤りを調べ、参照先を返す。"""
    target = resolve_table(db, spec.table_name, owner.schema_name)
    if target is None:
        raise FormulaError(f"参照先テーブルを管理対象から特定できません: {spec.table_name}")
    setting = db.get(ManagedTablePeriod, target.id)
    if setting is None:
        raise FormulaError(f"参照先テーブルに、適用期間の設定がありません: {spec.table_name}")
    names = [column for column, _ in spec.conditions]
    if sorted(names) != sorted(setting.key_columns):
        raise FormulaError(
            "LOOKUPASOFの条件の列は、適用期間の設定の「版を区別する列」と同じにしてください: "
            + ", ".join(setting.key_columns)
        )
    registered = {
        column.physical_column_name
        for column in target.columns
        if column.is_active and column.column_kind != "calculated"
    }
    missing = (spec.columns | setting.columns) - registered
    if missing:
        raise FormulaError("参照先に列がありません: " + ", ".join(sorted(missing)))
    return target


class DataEditorPeriodsMixin:
    def _period_columns(self, owner: ManagedTable, spec: AsOfSpec) -> tuple[ManagedTable | None, set[str]]:
        """（参照先, 値を求めるために読む列）。閲覧権限の検査に使う。"""
        target = resolve_table(self.db, spec.table_name, owner.schema_name)
        setting = self.db.get(ManagedTablePeriod, target.id) if target is not None else None
        return target, spec.columns | (setting.columns if setting else set())

    def _period_source(self, owner: ManagedTable, spec: AsOfSpec):
        """（参照先, 実テーブル, 設定）。設定がないなど、版を決められない場合はNone。"""
        target = resolve_table(self.db, spec.table_name, owner.schema_name)
        setting = self.db.get(ManagedTablePeriod, target.id) if target is not None else None
        if setting is None or sorted(column for column, _ in spec.conditions) != sorted(setting.key_columns):
            return None
        table = self._physical_table(target)
        if not spec.columns | setting.columns <= set(table.c.keys()):
            return None
        try:
            for column, node in spec.conditions:
                if node[0] == "literal":
                    self._coerce(table.c[column], node[1])
        except ValueError:
            return None
        return target, table, setting

    def _wanted_versions(self, specs, rows) -> dict[AsOfSpec, dict[tuple[str, ...], tuple[Any, ...]]]:
        wanted: dict[AsOfSpec, dict[tuple[str, ...], tuple[Any, ...]]] = {}
        for spec in specs:
            keys = wanted.setdefault(spec, {})
            for row in rows:
                key = tuple(row.get(name) for name in spec.references)
                if not any(is_blank(value) for value in key):
                    keys[group_key(key)] = key
        return wanted

    def _load_versions(self, table, setting, spec: AsOfSpec, keys, limit: int | None = None):
        """キーごとの版。keysがNoneなら、先頭からlimit行まで。"""
        columns = [table.c[column] for column, node in spec.conditions if node[0] == "reference"]
        start = table.c[setting.from_column]
        picked = [*columns, start, table.c[setting.to_column] if setting.to_column else start, table.c[spec.result_column]]
        stmt = select(*picked).where(
            start.is_not(None),
            *(
                table.c[column] == self._coerce(table.c[column], node[1])
                for column, node in spec.conditions
                if node[0] == "literal"
            ),
        )
        found: dict[tuple[str, ...], list[Revision]] = {}

        def collect(rows) -> None:
            for row in rows:
                end = to_date(row[-2]) if setting.to_column else None
                found.setdefault(group_key(row[:-3]), []).append(Revision(to_date(row[-3]), end, row[-1]))

        if keys is None:
            rows = self.db.execute(stmt.order_by(*columns, start).limit(limit)).all()
            collect(rows)
            if columns and len(rows) == limit:
                # 途中で切れたキーは、版がそろっていない。
                found.pop(group_key(rows[-1][:-3]), None)
            elif len(rows) == limit:
                collect(self.db.execute(stmt.order_by(start).offset(limit)))
        elif not columns:
            collect(self.db.execute(stmt))
        else:
            ordered = [keys[key] for key in sorted(keys)]
            for offset in range(0, len(ordered), VERSION_CHUNK_SIZE):
                chunk = ordered[offset:offset + VERSION_CHUNK_SIZE]
                matches = columns[0].in_([key[0] for key in chunk]) if len(columns) == 1 else tuple_(*columns).in_(chunk)
                collect(self.db.execute(stmt.where(matches)))
        return found

    @staticmethod
    def _as_of_resolver(single, versions: dict[AsOfSpec, dict | None]) -> LookupResolver:
        def resolve(spec: AsOfSpec, values: dict[str, Any]):
            found = versions.get(spec)
            if found is None:
                raise FormulaError("参照先の適用期間を特定できません。")
            key = [values.get(name) for name in spec.references]
            if any(is_blank(value) for value in key):
                return None
            revision = as_of(found.get(group_key(key), []), to_date(values.get(spec.basis)))
            return revision.value if revision else None

        return LookupResolver(single, resolve)

    def _rule_versions(self, managed: ManagedTable, rules, rows, lock: bool) -> dict[AsOfSpec, dict | None]:
        """入力ルールの判定に使う版。"""
        sources, loads = {}, {}
        for rule in rules:
            targets = [values for values, changed in rows if rule.applies_to(changed)]
            for spec, keys in self._wanted_versions(rule.periods, targets).items():
                sources[spec] = self._period_source(managed, spec)
                loads.setdefault(spec, {}).update(keys)
        if lock:
            shared, exclusive = {}, {}
            for spec, keys in loads.items():
                if sources[spec] is not None:
                    target = sources[spec][0]
                    # 自分の表の版は、この後に書き込みの側としてもロックするため、初めから排他にする。
                    locks = exclusive if target.id == managed.id else shared
                    locks.setdefault(target.id, set()).update(self._version_keys(spec, keys.values()))
            self._lock_versions(exclusive, True)
            self._lock_versions(shared, False)
        return {
            spec: None if sources[spec] is None else self._load_versions(*sources[spec][1:], spec, keys)
            for spec, keys in loads.items()
        }

    @staticmethod
    def _version_keys(spec: AsOfSpec, keys) -> set[str]:
        """版のキーを、列の順序によらない文字列にする。"""
        result = set()
        for key in keys:
            remaining = iter(key)
            pairs = sorted(
                (column, group_key([next(remaining) if node[0] == "reference" else node[1]])[0])
                for column, node in spec.conditions
            )
            result.add(json.dumps(pairs, ensure_ascii=False))
        return result

    def _lock_versions(self, locks: dict[int, set[str]], exclusive: bool) -> None:
        """版を使う判定（共有）と、版の変更（排他）を、コミットまで互いに待たせる。

        判定した後に新しい版が登録される、または登録中の版を見落とすことを防ぐ。
        まだない版の行はロックできないため、行ではなくキーの勧告ロックを使う。
        """
        if self.db.get_bind().dialect.name != "postgresql":
            return
        function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
        # 取得する順序をそろえ、デッドロックを起こりにくくする。
        for table_id in sorted(locks):
            buckets = sorted(
                {int.from_bytes(hashlib.sha256(key.encode()).digest()[:4], "big") % LOCK_BUCKETS for key in locks[table_id]}
            )
            self.db.execute(
                text(f"SELECT {function}(CAST(:table_id AS int), bucket) FROM unnest(CAST(:buckets AS int[])) AS bucket"),
                {"table_id": table_id, "buckets": buckets},
            ).all()

    def _version_clause(self, owner_table, table, managed: ManagedTable, spec: AsOfSpec, changes, lock: bool):
        """版の変更で判定が変わりうる行の（条件, 値の数）。なければNone。"""
        setting = self.db.get(ManagedTablePeriod, managed.id)
        if setting is None:
            return None
        used = spec.columns | setting.columns
        keys, starts = {}, []
        for before, after in changes:
            if not self._touches(before, after, used):
                continue
            for row in (before, after):
                key = self._group_of(table, spec, row)
                start = to_date(row.get(setting.from_column)) if row else None
                if key is not None and start is not None and not any(is_blank(value) for value in key):
                    keys[group_key(key)] = tuple(key)
                    starts.append(start)
        if not keys:
            return None
        if lock:
            self._lock_versions({managed.id: self._version_keys(spec, keys.values())}, True)
        basis, first = owner_table.c[spec.basis], min(starts)
        if isinstance(basis.type, DateTime):
            first = datetime(first.year, first.month, first.day)
        columns = [owner_table.c[name] for name in spec.references]
        if not columns:
            return basis >= first, 1
        values = list(keys.values())
        matches = columns[0].in_([value[0] for value in values]) if len(columns) == 1 else tuple_(*columns).in_(values)
        # 開始日より前の行は、その版の影響を受けない。
        return and_(matches, basis >= first), len(values) * len(columns)

    def _version_payload(self, versions: dict[AsOfSpec, dict | None]) -> dict[str, Any]:
        """画面の計算に渡す版。キーの作り方は frontend/src/formula.js と合わせる。"""
        return {
            spec.payload_name: {
                json.dumps(key, ensure_ascii=False, separators=(",", ":")): [
                    [row.start.isoformat(), row.end.isoformat() if row.end else None, self._payload_value(row.value)]
                    for row in rows
                ]
                for key, rows in found.items()
            }
            for spec, found in versions.items()
            if found is not None
        }
