from __future__ import annotations

import hashlib
import hmac
import json
import math
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    Uuid,
    and_,
    cast,
    func,
    inspect,
    or_,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError, NoSuchTableError
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.models.audit_log import AuditLog
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.user import User
from app.services.data_permission_service import DataPermissionService
from app.services.data_editor_constants import SYSTEM_WRITE_COLUMNS
from app.services.data_editor_csv import DataEditorCsvMixin
from app.services.data_editor_impact import DataEditorImpactMixin
from app.services.data_editor_periods import VERSION_PREVIEW_SIZE, DataEditorPeriodsMixin
from app.services.data_editor_protection import DataEditorProtectionMixin
from app.services.data_editor_rules import DataEditorRulesMixin, resolve_managed_table
from app.services.data_editor_validation import DataEditorValidationMixin
from app.services.data_editor_violations import DataEditorViolationsMixin, row_key_hash
from app.services.formula_engine import FormulaError, asof_specs, evaluate_formula, lookup_specs, parse_formula
from app.services.data_change_events import data_change_events


# 参照先を閲覧する権限がない計算列に、値の代わりに表示する。frontend/src/formula.jsと合わせる。
RESTRICTED_VALUE = "（閲覧権限なし）"


class DataEditorService(
    DataEditorValidationMixin, DataEditorRulesMixin, DataEditorViolationsMixin, DataEditorCsvMixin,
    DataEditorImpactMixin, DataEditorPeriodsMixin, DataEditorProtectionMixin,
):
    """Safely exposes only tables registered in the metadata catalogue."""

    def __init__(self, db: Session):
        self.db = db
        self._readable_cache: dict[tuple[int, int], set[str] | None] = {}
        # リクエストごとに作るため、表の構造は1回だけ調べて使い回す。
        self._table_cache: dict[int, Table] = {}
        # CSV取込で、まとめて確認した参照先の値（列のIDごとの、ある値とない値）。
        self._known_references: dict[int, tuple[set[Any], set[Any]]] = {}

    def _schema(self, configured_schema: str) -> str | None:
        # SQLite is used by tests and has no PostgreSQL-style public schema.
        return None if self.db.bind.dialect.name == "sqlite" else configured_schema

    def _managed_table(self, table_id: int) -> ManagedTable:
        row = self.db.scalar(
            select(ManagedTable)
            .options(
                selectinload(ManagedTable.columns).selectinload(
                    ManagedColumn.representative_values
                )
            )
            .where(ManagedTable.id == table_id, ManagedTable.is_active.is_(True))
        )
        if row is None:
            raise HTTPException(status_code=404, detail="管理対象テーブルが見つかりません。")
        return row

    def _physical_table(self, managed: ManagedTable) -> Table:
        if managed.id not in self._table_cache:
            self._table_cache[managed.id] = self._reflect(managed)
        return self._table_cache[managed.id]

    def _reflect(self, managed: ManagedTable) -> Table:
        try:
            return Table(
                managed.physical_table_name,
                MetaData(),
                schema=self._schema(managed.schema_name),
                # Reuse the Session connection already checked out by
                # _managed_table(). Using the Engine here checks out a second
                # connection per request and can exhaust the pool during scroll.
                autoload_with=self.db.connection(),
                # 外部キーの先の表までは調べない。
                resolve_fks=False,
                extend_existing=True,
            )
        except NoSuchTableError as exc:
            raise HTTPException(
                status_code=409,
                detail="メタ情報に対応する実テーブルが存在しません。管理者に確認してください。",
            ) from exc

    def _editor_columns(self, managed: ManagedTable, table: Table) -> list[ManagedColumn]:
        actual = set(table.c.keys())
        return sorted(
            [
                c
                for c in managed.columns
                if c.is_active
                and c.physical_column_name != "is_active"
                and (c.column_kind == "calculated" or c.physical_column_name in actual)
            ],
            key=lambda c: (c.sort_order is None, c.sort_order or 0, c.id),
        )

    @staticmethod
    def _json_value(value: Any) -> Any:
        """画面への応答と変更履歴に使える値。JSONにできない型は文字列にする。"""
        if value is None or isinstance(value, (bool, int, str)):
            return value
        if isinstance(value, float):
            return value if math.isfinite(value) else str(value)
        if isinstance(value, (datetime, date, time)):
            return value.isoformat()
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(value).hex()
        if isinstance(value, dict):
            return {str(key): DataEditorService._json_value(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [DataEditorService._json_value(item) for item in value]
        return str(value)

    @staticmethod
    def _escaped_like(value: Any) -> str:
        return str(value).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def _column_filter_conditions(
        self, table: Table, visible_names: set[str], raw_filters: str | None
    ) -> tuple[list[Any], list[dict[str, Any]]]:
        if not raw_filters:
            return [], []
        try:
            filters = json.loads(raw_filters)
        except (TypeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail="列フィルターの形式が正しくありません。") from exc
        if not isinstance(filters, list) or len(filters) > 50:
            raise HTTPException(status_code=400, detail="列フィルターは50件以内で指定してください。")

        conditions = []
        normalized = []
        for item in filters:
            if not isinstance(item, dict):
                raise HTTPException(status_code=400, detail="列フィルターの形式が正しくありません。")
            name = item.get("column")
            operator = item.get("operator")
            if not isinstance(name, str) or name not in visible_names:
                raise HTTPException(status_code=400, detail="表示権限のない列はフィルターできません。")
            if name not in table.c:
                raise HTTPException(status_code=400, detail="計算列はフィルターできません。")
            column = table.c[name]
            value = item.get("value")
            value_to = item.get("value_to")
            is_uuid = isinstance(column.type, Uuid)
            is_text = isinstance(column.type, (String, Text))
            text_column = cast(column, String) if is_uuid else column
            is_ordered = isinstance(column.type, (Integer, Numeric, Date, DateTime))

            try:
                if operator not in {"empty", "not_empty"} and value in (None, ""):
                    raise ValueError("フィルター値を入力してください。")
                if operator == "between" and value_to in (None, ""):
                    raise ValueError("範囲の上限を入力してください。")
                if operator == "empty":
                    condition = or_(column.is_(None), column == "") if is_text else column.is_(None)
                elif operator == "not_empty":
                    condition = and_(column.is_not(None), column != "") if is_text else column.is_not(None)
                elif operator == "contains" and (is_text or is_uuid):
                    condition = text_column.ilike(f"%{self._escaped_like(value)}%", escape="\\")
                elif operator == "starts_with" and (is_text or is_uuid):
                    condition = text_column.ilike(f"{self._escaped_like(value)}%", escape="\\")
                elif operator == "equals":
                    condition = column == self._coerce(column, value)
                elif operator in {"gte", "lte"} and is_ordered:
                    coerced = self._coerce(column, value)
                    condition = column >= coerced if operator == "gte" else column <= coerced
                elif operator == "between" and is_ordered:
                    condition = column.between(
                        self._coerce(column, value), self._coerce(column, value_to)
                    )
                else:
                    raise ValueError("この列では指定された条件を使用できません。")
            except (TypeError, ValueError, InvalidOperation) as exc:
                raise HTTPException(
                    status_code=400,
                    detail=f"{name} のフィルター値が正しくありません。",
                ) from exc
            conditions.append(condition)
            normalized.append(
                {
                    "column": name,
                    "operator": operator,
                    "value": value,
                    "value_to": value_to,
                }
            )
        return conditions, normalized

    def list_tables(self, user: User) -> list[dict[str, Any]]:
        rows = self.db.scalars(
            select(ManagedTable)
            .options(selectinload(ManagedTable.columns))
            .where(ManagedTable.is_active.is_(True))
            .order_by(ManagedTable.logical_table_name)
        ).all()
        # Engineを渡すと、2本目のDB接続を使ってしまう。
        inspector = inspect(self.db.connection())
        allowed_ids = DataPermissionService(self.db).list_allowed_table_ids(user)
        result = []
        for row in rows:
            if allowed_ids is not None and row.id not in allowed_ids:
                continue
            permission = DataPermissionService(self.db).get(user, row.id)
            schema = self._schema(row.schema_name)
            available = inspector.has_table(row.physical_table_name, schema=schema)
            reason = None
            if available:
                pk = inspector.get_pk_constraint(row.physical_table_name, schema=schema).get(
                    "constrained_columns"
                ) or []
                if not pk:
                    available = False
                    reason = "主キーがないため編集できません"
            else:
                reason = "実テーブルが未作成です"
            result.append(
                {
                    "id": row.id,
                    "schema_name": row.schema_name,
                    "physical_name": row.physical_table_name,
                    "logical_name": row.logical_table_name,
                    "description": row.description,
                    "available": available,
                    "unavailable_reason": reason,
                    "can_edit": DataPermissionService.can_edit(user, permission),
                }
            )
        return result

    def describe(self, table_id: int) -> tuple[ManagedTable, Table, list[ManagedColumn], list[str]]:
        managed = self._managed_table(table_id)
        table = self._physical_table(managed)
        columns = self._editor_columns(managed, table)
        pk_names = [column.name for column in table.primary_key.columns]
        if not pk_names:
            raise HTTPException(status_code=409, detail="主キーのないテーブルは編集できません。")
        return managed, table, columns, pk_names

    def list_rows(
        self, table_id: int, page: int, page_size: int, keyword: str | None,
        user: User | None = None, filters: str | None = None,
        include_metadata: bool = True, include_total: bool = True,
    ) -> dict[str, Any]:
        managed, table, columns, pk_names = self.describe(table_id)
        if user is None:
            raise HTTPException(status_code=401, detail="認証が必要です。")
        permission = DataPermissionService(self.db).get(user, table_id)
        all_names = [column.physical_column_name for column in columns]
        visible_names = DataPermissionService.visible_names(user, permission, all_names)
        editable_names = DataPermissionService.editable_names(user, permission, all_names)
        visible_columns = [column for column in columns if column.physical_column_name in visible_names]
        can_edit = DataPermissionService.can_edit(user, permission)
        page = max(page, 1)
        page_size = min(max(page_size, 1), 200)
        physical_columns = [column for column in columns if column.column_kind != "calculated"]
        names = [column.physical_column_name for column in physical_columns]
        select_names = self._select_names(table, names + pk_names)
        conditions = []
        keyword = (keyword or "").strip()
        if keyword:
            searchable = [
                cast(table.c[name], String).ilike(f"%{keyword}%")
                for name in names
                if name in visible_names
                if isinstance(table.c[name].type, (String, Text))
            ]
            if searchable:
                conditions.append(or_(*searchable))
        filter_conditions, normalized_filters = self._column_filter_conditions(
            table, visible_names, filters
        )
        conditions.extend(filter_conditions)
        count_stmt = select(func.count()).select_from(table)
        stmt = select(*(table.c[name] for name in select_names))
        if conditions:
            count_stmt = count_stmt.where(*conditions)
            stmt = stmt.where(*conditions)
        stmt = stmt.order_by(*(table.c[name] for name in pk_names)).offset((page - 1) * page_size).limit(page_size)
        total = (self.db.scalar(count_stmt) or 0) if include_total else None
        raw_rows = [dict(row._mapping) for row in self.db.execute(stmt)]
        calculated_rows, lookup_maps, restricted = self._calculate_rows(
            managed, raw_rows, visible_columns, user
        )
        returned_names = visible_names | set(pk_names)
        rows = [
            {name: value for name, value in row.items() if name in returned_names}
            | {"version": self._row_version(managed, table, raw)}
            for row, raw in zip(calculated_rows, raw_rows, strict=True)
        ]
        violations = self.open_violations(
            managed, visible_names, [self._row_key(raw, pk_names) for raw in raw_rows]
        )
        if violations:
            for row, raw in zip(rows, raw_rows, strict=True):
                messages = violations.get(row_key_hash(self._row_key(raw, pk_names)))
                if messages:
                    row["__violations"] = messages
        result = {
            "rows": rows,
            "lookup_maps": lookup_maps,
            "page": page,
            "page_size": page_size,
        }
        if include_total:
            result["total"] = total
        if include_metadata:
            rule_messages: dict[str, list[str]] = {}
            active_rules = self._active_rules(managed)
            for rule in active_rules:
                rule_messages.setdefault(rule.target, []).append(rule.message)
            result.update(
                {
                    "table": {
                        "id": managed.id,
                        "logical_name": managed.logical_table_name,
                        "physical_name": f"{managed.schema_name}.{managed.physical_table_name}",
                    },
                    "columns": [
                        self._column_payload(
                            column,
                            None if column.column_kind == "calculated" else table.c[column.physical_column_name],
                            pk_names,
                            can_edit and column.physical_column_name in editable_names,
                            user,
                        )
                        | {
                            "rules": rule_messages.get(column.physical_column_name, []),
                            "restricted": column.physical_column_name in restricted,
                        }
                        for column in visible_columns
                    ],
                    "primary_keys": pk_names,
                    "can_edit": can_edit,
                    "period_protected": self.period_protected(managed),
                    "has_rules": bool(active_rules),
                    "has_dependents": bool(can_edit) and self.has_dependents(managed),
                    "filters": normalized_filters,
                }
            )
        return result

    def _column_payload(
        self, metadata: ManagedColumn, column, pk_names: list[str], permission_editable: bool,
        user: User,
    ) -> dict[str, Any]:
        data_type = "text"
        if column is None:
            normalized = metadata.data_type.lower()
            if normalized in {"integer", "bigint", "smallint"}:
                data_type = "integer"
            elif normalized in {"numeric", "decimal", "float", "double"}:
                data_type = "number"
            elif normalized in {"boolean", "bool"}:
                data_type = "boolean"
        elif isinstance(column.type, Boolean):
            data_type = "boolean"
        elif isinstance(column.type, Integer):
            data_type = "integer"
        elif isinstance(column.type, Numeric):
            data_type = "number"
        elif isinstance(column.type, DateTime):
            data_type = "datetime"
        elif isinstance(column.type, Date):
            data_type = "date"
        options = [
            {"value": option.value, "label": option.label}
            for option in sorted(
                (option for option in metadata.representative_values if option.is_active),
                key=lambda option: (option.sort_order is None, option.sort_order or 0, option.id),
            )
        ]
        options_truncated = options_restricted = False
        if not options and column is not None and metadata.is_foreign_key:
            options, options_truncated, options_restricted = self._foreign_options(metadata, user)
        return {
            "name": metadata.physical_column_name,
            "label": metadata.logical_column_name,
            "type": data_type,
            "nullable": True if column is None else column.nullable,
            "primary_key": False if column is None else column.name in pk_names,
            "editable": permission_editable and column is not None and column.name not in SYSTEM_WRITE_COLUMNS and column.name not in pk_names and column.name != "is_active",
            "calculated": column is None,
            "formula": metadata.calculation_formula if column is None else None,
            "description": metadata.description,
            "input_format": metadata.input_format,
            "value_range": metadata.value_range,
            "foreign_key": metadata.is_foreign_key,
            "max_length": None if column is None else getattr(column.type, "length", None),
            "options": options,
            "options_truncated": options_truncated,
            "options_restricted": options_restricted,
        }

    def _can_read(self, user: User, target: ManagedTable, *names: str) -> bool:
        key = (user.id, target.id)
        if key not in self._readable_cache:
            self._readable_cache[key] = DataPermissionService(self.db).readable_names(user, target)
        readable = self._readable_cache[key]
        return readable is None or readable.issuperset(names)

    def _foreign_options(
        self, metadata: ManagedColumn, user: User
    ) -> tuple[list[dict[str, Any]], bool, bool]:
        """（選択肢, 件数が多く省略したか, 権限がなく出せないか）を返す。"""
        key_name = metadata.foreign_column_name or ""
        target = resolve_managed_table(
            self.db, metadata.foreign_table_name or "", metadata.table.schema_name
        )
        if target is None:
            return [], False, False
        if not self._can_read(user, target, key_name):
            return [], False, True
        target_table = self._physical_table(target)
        if key_name not in target_table.c:
            return [], False, False
        label_name = (
            "name" if "name" in target_table.c and self._can_read(user, target, "name") else key_name
        )
        stmt = select(target_table.c[key_name], target_table.c[label_name]).order_by(
            target_table.c[key_name]
        )
        rows = self.db.execute(stmt.limit(1001)).all()
        return (
            [
                {"value": self._json_value(row[0]), "label": self._json_value(row[1])}
                for row in rows[:1000]
            ],
            len(rows) > 1000,
            False,
        )

    def _restricted_names(
        self, managed: ManagedTable, columns: list[ManagedColumn], user: User
    ) -> set[str]:
        """LOOKUPの参照先を閲覧する権限がないため、値を出せない計算列。"""
        restricted = set()
        for metadata in columns:
            if metadata.column_kind != "calculated" or not metadata.calculation_formula:
                continue
            try:
                specs = lookup_specs(metadata.calculation_formula)
                periods = asof_specs(metadata.calculation_formula)
            except FormulaError:
                continue
            for spec in specs:
                target = resolve_managed_table(self.db, spec.table_name, managed.schema_name)
                if target is not None and not self._can_read(
                    user, target, spec.key_column, spec.result_column
                ):
                    restricted.add(metadata.physical_column_name)
            for spec in periods:
                target, names = self._period_columns(managed, spec)
                if target is not None and not self._can_read(user, target, *names):
                    restricted.add(metadata.physical_column_name)
        return restricted

    def _calculate_rows(
        self, managed: ManagedTable, rows: list[dict[str, Any]],
        columns: list[ManagedColumn], user: User,
    ) -> tuple[list[dict[str, Any]], dict[str, Any], set[str]]:
        restricted = self._restricted_names(managed, columns, user)
        allowed = [column for column in columns if column.physical_column_name not in restricted]
        lookup, lookup_maps = self._lookup_resolver(managed, rows, allowed)
        calculated = [
            self._with_calculations(row, allowed, lookup) | dict.fromkeys(restricted, RESTRICTED_VALUE)
            for row in rows
        ]
        return calculated, lookup_maps, restricted

    def _with_calculations(
        self,
        row: dict[str, Any],
        columns: list[ManagedColumn],
        lookup=None,
    ) -> dict[str, Any]:
        result = dict(row)
        for metadata in columns:
            if metadata.column_kind != "calculated" or not metadata.calculation_formula:
                continue
            try:
                formula = parse_formula(metadata.calculation_formula)
                result[metadata.physical_column_name] = evaluate_formula(formula, result, lookup)
            except FormulaError:
                result[metadata.physical_column_name] = "#CALC!"
        return {key: self._json_value(value) for key, value in result.items()}

    def _lookup_resolver(
        self, managed: ManagedTable, rows: list[dict[str, Any]], columns: list[ManagedColumn]
    ):
        # 権限はここでは見ない。呼び出しは_calculate_rowsを通す。
        cache: dict[tuple[str, str, str], dict[Any, Any]] = {}
        periods = {}
        for metadata in columns:
            if metadata.column_kind != "calculated" or not metadata.calculation_formula:
                continue
            try:
                specs = lookup_specs(metadata.calculation_formula)
                periods.update(dict.fromkeys(asof_specs(metadata.calculation_formula)))
            except FormulaError:
                continue
            for spec in specs:
                cache_key = (spec.table_name, spec.key_column, spec.result_column)
                if cache_key in cache:
                    continue
                target = resolve_managed_table(self.db, spec.table_name, managed.schema_name)
                if target is None:
                    cache[cache_key] = {}
                    continue
                target_table = self._physical_table(target)
                if spec.key_column not in target_table.c or spec.result_column not in target_table.c:
                    cache[cache_key] = {}
                    continue
                keys = {
                    row.get(spec.local_reference)
                    for row in rows
                    if row.get(spec.local_reference) not in (None, "")
                }
                preview = self.db.execute(
                    select(target_table.c[spec.key_column], target_table.c[spec.result_column])
                    .order_by(target_table.c[spec.key_column])
                    .limit(1000)
                )
                mapping = {item[0]: item[1] for item in preview}
                missing_keys = keys - set(mapping)
                if missing_keys:
                    additional = self.db.execute(
                        select(target_table.c[spec.key_column], target_table.c[spec.result_column]).where(
                            target_table.c[spec.key_column].in_(missing_keys)
                        )
                    )
                    mapping.update({item[0]: item[1] for item in additional})
                cache[cache_key] = mapping

        def resolve(table_name: str, key_column: str, value: Any, result_column: str):
            return cache.get((table_name, key_column, result_column), {}).get(value)

        payload = {
            "|".join(key): {
                str(item_key): self._payload_value(item_value)
                for item_key, item_value in values.items()
            }
            for key, values in cache.items()
        }
        versions = {}
        for spec, keys in self._wanted_versions(periods, rows).items():
            source = self._period_source(managed, spec)
            if source is None:
                versions[spec] = None
                continue
            # 入力中の値にも使えるよう、先頭の版も渡す。表示中の行の版は、必ずそろえる。
            found = self._load_versions(*source[1:], spec, None, VERSION_PREVIEW_SIZE)
            missing = {key: value for key, value in keys.items() if key not in found}
            if missing:
                found |= self._load_versions(*source[1:], spec, missing)
            versions[spec] = found
        return self._as_of_resolver(resolve, versions), payload | self._version_payload(versions)

    def _payload_value(self, value: Any) -> Any:
        # 画面の数式で数値として扱えるよう、Decimalは文字列ではなく数値で渡す。
        return float(value) if isinstance(value, Decimal) else self._json_value(value)

    @staticmethod
    def _key_clause(table: Table, pk_names: list[str], key: dict[str, Any]):
        if set(key) != set(pk_names):
            raise HTTPException(status_code=400, detail="主キーが正しくありません。")
        values = dict(key)
        for name in pk_names:
            if isinstance(table.c[name].type, Uuid) and not isinstance(values[name], UUID):
                try:
                    values[name] = UUID(str(values[name]))
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail="主キーが正しくありません。") from exc
        return and_(*(table.c[name] == values[name] for name in pk_names))

    def _visible_row(
        self, row: dict[str, Any], managed: ManagedTable, table: Table, columns: list[ManagedColumn],
        pk_names: list[str], user: User, permission,
    ) -> dict[str, Any]:
        result = self._calculate_rows(managed, [row], columns, user)[0][0]
        visible = DataPermissionService.visible_names(
            user, permission, [column.physical_column_name for column in columns]
        ) | set(pk_names)
        return {name: value for name, value in result.items() if name in visible} | {
            "version": self._row_version(managed, table, row)
        }

    @staticmethod
    def _select_names(table: Table, names: list[str]) -> list[str]:
        # version列がないテーブルは、行全体から競合検知用の値を作る。
        extra = ["version"] if "version" in table.c else list(table.c.keys())
        return list(dict.fromkeys(names + extra))

    def _row_version(self, managed: ManagedTable, table: Table, row) -> Any:
        """競合検知に使う値。version列がなければ、行の内容から作った推測できない文字列。"""
        if "version" in table.c:
            return row["version"]
        values = {name: self._json_value(row[name]) for name in table.c.keys()}
        source = json.dumps([managed.id, values], sort_keys=True, default=str, ensure_ascii=False)
        # 見えない列の値を総当たりで推測されないよう、鍵付きのハッシュにする。
        return hmac.new(settings.secret_key.encode(), source.encode(), hashlib.sha256).hexdigest()[:32]

    def related_table_ids(self, table_id: int, user: User) -> set[int]:
        """表示中の内容が影響を受けるテーブル（自身と、値を見られる参照先）。"""
        managed, _, columns, _ = self.describe(table_id)
        permission = DataPermissionService(self.db).get(user, table_id)
        visible = DataPermissionService.visible_names(
            user, permission, [column.physical_column_name for column in columns]
        )
        related = {table_id}
        for column in columns:
            if column.physical_column_name not in visible:
                continue
            references = []
            if column.column_kind == "calculated" and column.calculation_formula:
                try:
                    references = [
                        (spec.table_name, spec.key_column, spec.result_column)
                        for spec in lookup_specs(column.calculation_formula)
                    ] + [
                        (spec.table_name, *self._period_columns(managed, spec)[1])
                        for spec in asof_specs(column.calculation_formula)
                    ]
                except FormulaError:
                    continue
            elif column.is_foreign_key:
                references = [(column.foreign_table_name or "", column.foreign_column_name or "")]
            for name, *keys in references:
                target = resolve_managed_table(self.db, name, managed.schema_name)
                if target is not None and self._can_read(user, target, *keys):
                    related.add(target.id)
        return related

    def _conflict(self, latest: dict[str, Any], *context) -> HTTPException:
        # 画面で自分の入力と見比べられるよう、閲覧できる範囲で最新の行を返す。
        return HTTPException(
            status_code=409,
            detail={
                "message": "他の利用者が更新しました。再読み込みしてください。",
                "current": self._visible_row(latest, *context),
            },
        )

    def _update_row(self, table: Table, clause, before, values: dict[str, Any]) -> bool:
        """読み取り時点のversionを条件に更新する。先に更新されていた場合はFalse。"""
        if "version" in table.c:
            clause = and_(clause, table.c.version == before["version"])
        return self.db.execute(update(table).where(clause).values(**values)).rowcount == 1

    @staticmethod
    def _changed_names(before: dict[str, Any], after: dict[str, Any]) -> set[str]:
        return {
            name for name in after
            if name not in SYSTEM_WRITE_COLUMNS and before.get(name) != after[name]
        }

    def _enforce_rules(
        self, managed: ManagedTable, after: dict[str, Any], changed: set[str] | None,
        user: User,
    ) -> None:
        errors = self._rule_violations(
            managed, self._active_rules(managed), [(after, changed)], user=user
        )[0]
        if errors:
            self.db.rollback()
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "入力ルールに違反しています: " + " ".join(errors.values()),
                    "fields": errors,
                },
            )

    def create(self, table_id: int, values: dict[str, Any], user: User, reason: str = "") -> dict[str, Any]:
        managed, table, columns, pk_names = self.describe(table_id)
        permission = DataPermissionService(self.db).get(user, table_id)
        if not DataPermissionService.can_edit(user, permission):
            raise HTTPException(status_code=403, detail="このテーブルを編集する権限がありません。")
        editable_names = DataPermissionService.editable_names(
            user, permission, [column.physical_column_name for column in columns]
        ) - set(pk_names)
        data = self._write_values(table, columns, values, editable_names)
        for name, value in {
            "created_by": user.id,
            "updated_by": user.id,
            "version": 1,
            "is_active": True,
        }.items():
            if name in table.c:
                data[name] = value
        try:
            result = self.db.execute(table.insert().values(**data))
            key_values = list(result.inserted_primary_key)
            key = dict(zip(pk_names, key_values, strict=True))
            row = self.db.execute(select(table).where(self._key_clause(table, pk_names, key))).mappings().one()
            self._enforce_rules(managed, dict(row), None, user)
            changes = [(None, dict(row))]
            correction = self.enforce_periods(managed, table, pk_names, changes, user, reason)
            self.track_violations(managed, table, pk_names, changes)
            self.record_corrections(correction, [self._audit(managed, row, "INSERT", None, dict(row), user)])
            data_change_events.publish(self.db, managed.id, user.id)
            self.db.commit()
            return self._visible_row(dict(row), managed, table, columns, pk_names, user, permission)
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(status_code=409, detail="一意制約または関連データの制約に違反しています。") from exc

    def update(
        self, table_id: int, key: dict[str, Any], values: dict[str, Any], version: int | str | None, user: User,
        reason: str = "",
    ) -> dict[str, Any]:
        managed, table, columns, pk_names = self.describe(table_id)
        permission = DataPermissionService(self.db).get(user, table_id)
        if not DataPermissionService.can_edit(user, permission):
            raise HTTPException(status_code=403, detail="このテーブルを編集する権限がありません。")
        clause = self._key_clause(table, pk_names, key)
        # 検証から保存までの間に変わらないよう、行をロックする（SQLiteでは無視される）。
        before = self.db.execute(select(table).where(clause).with_for_update()).mappings().one_or_none()
        if before is None:
            raise HTTPException(status_code=404, detail="対象行が見つかりません。")
        if version != self._row_version(managed, table, before):
            raise self._conflict(dict(before), managed, table, columns, pk_names, user, permission)
        editable_names = DataPermissionService.editable_names(
            user, permission, [column.physical_column_name for column in columns]
        ) - set(pk_names)
        data = self._write_values(table, columns, values, editable_names)
        if "updated_by" in table.c:
            data["updated_by"] = user.id
        if "updated_at" in table.c:
            data["updated_at"] = func.now()
        if "version" in table.c:
            data["version"] = table.c.version + 1
        try:
            if not self._update_row(table, clause, before, data):
                self.db.rollback()
                latest = self.db.execute(select(table).where(clause)).mappings().one_or_none()
                if latest is None:
                    raise HTTPException(status_code=404, detail="対象行が見つかりません。")
                raise self._conflict(dict(latest), managed, table, columns, pk_names, user, permission)
            after = self.db.execute(select(table).where(clause)).mappings().one()
            self._enforce_rules(managed, dict(after), self._changed_names(dict(before), dict(after)), user)
            changes = [(dict(before), dict(after))]
            correction = self.enforce_periods(managed, table, pk_names, changes, user, reason)
            self.track_violations(managed, table, pk_names, changes)
            log = self._audit(managed, after, "UPDATE", dict(before), dict(after), user)
            self.record_corrections(correction, [log])
            data_change_events.publish(self.db, managed.id, user.id)
            self.db.commit()
            return self._visible_row(dict(after), managed, table, columns, pk_names, user, permission)
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(status_code=409, detail="一意制約または関連データの制約に違反しています。") from exc

    def validate_rows(
        self, table_id: int, items: list[dict[str, Any]], user: User
    ) -> list[dict[str, str]]:
        """保存せずに入力を検査し、行ごとに {列: エラー文} を返す。保存時には必ず判定し直す。"""
        managed, table, columns, pk_names = self.describe(table_id)
        permission = DataPermissionService(self.db).get(user, table_id)
        if not DataPermissionService.can_edit(user, permission):
            raise HTTPException(status_code=403, detail="このテーブルを編集する権限がありません。")
        editable_names = DataPermissionService.editable_names(
            user, permission, [column.physical_column_name for column in columns]
        ) - set(pk_names)
        results: list[dict[str, str]] = [{} for _ in items]
        targets, pending = [], []
        for index, item in enumerate(items):
            values = {}
            for name, value in item["values"].items():
                try:
                    values |= self._write_values(table, columns, {name: value}, editable_names)
                except HTTPException as exc:
                    if not isinstance(exc.detail, dict):
                        raise
                    results[index] |= exc.detail.get("fields", {})
            if item["key"] is None:
                # 新規行は入力途中なので、入力済みの列に関係するルールだけを判定する。
                after = {name: None for name in table.c.keys()} | values
                targets.append((index, after, set(values)))
                pending.append((None, after))
                continue
            before = self.db.execute(
                select(table).where(self._key_clause(table, pk_names, item["key"]))
            ).mappings().one_or_none()
            if before is not None:
                after = dict(before) | values
                targets.append((index, after, self._changed_names(dict(before), after)))
                pending.append((dict(before), after))
        violations = self._rule_violations(
            managed, self._active_rules(managed), [(after, changed) for _, after, changed in targets],
            lock=False, user=user, pending=pending,
        )
        self.db.rollback()
        for (index, _, _), errors in zip(targets, violations, strict=True):
            results[index] = errors | results[index]
        return results

    def revert_audit(self, audit_id: int, user: User, reason: str = "") -> dict[str, Any]:
        if user.role != "admin":
            raise HTTPException(status_code=403, detail="変更を取り消す権限がありません。")
        log = self.db.get(AuditLog, audit_id)
        if log is None:
            raise HTTPException(status_code=404, detail="変更履歴が見つかりません。")
        if not log.entity_type.startswith("data:") or log.operation == "REVERT":
            raise HTTPException(status_code=409, detail="この変更履歴は取り消しできません。")
        physical = log.entity_type.removeprefix("data:")
        schema_name, _, table_name = physical.rpartition(".")
        managed = self.db.scalar(
            select(ManagedTable).where(
                ManagedTable.schema_name == (schema_name or "public"),
                ManagedTable.physical_table_name == table_name,
                ManagedTable.is_active.is_(True),
            )
        )
        if managed is None:
            raise HTTPException(status_code=409, detail="対象テーブルが管理対象ではありません。")
        table = self._physical_table(managed)
        pk_names = [column.name for column in table.primary_key.columns]
        before_snapshot = log.before_data or {}
        after_snapshot = log.after_data or {}
        key_source = after_snapshot or before_snapshot
        if not all(name in key_source for name in pk_names):
            raise HTTPException(status_code=409, detail="履歴に主キー情報がないため取り消せません。")
        key = {name: self._coerce(table.c[name], key_source[name]) for name in pk_names}
        clause = self._key_clause(table, pk_names, key)
        current = self.db.execute(select(table).where(clause).with_for_update()).mappings().one_or_none()
        if current is None:
            raise HTTPException(status_code=409, detail="対象データが存在しないため取り消せません。")
        if "version" in table.c:
            changed_later = after_snapshot.get("version") != current["version"]
        else:
            changed_later = any(
                name in table.c and self._json_value(current[name]) != value
                for name, value in after_snapshot.items()
            )
        if changed_later:
            raise HTTPException(
                status_code=409,
                detail="この変更後に別の更新があります。最新の変更から順に取り消してください。",
            )

        if log.operation == "INSERT" or (log.operation == "IMPORT" and not log.before_data):
            raise HTTPException(status_code=409, detail="登録操作は取り消せません。対象行を編集してください。")
        changed_names = {
            name
            for name in set(before_snapshot) | set(after_snapshot)
            if name in table.c
            and name not in pk_names
            and name not in SYSTEM_WRITE_COLUMNS
            and name != "is_active"
            and before_snapshot.get(name) != after_snapshot.get(name)
        }
        if not changed_names:
            raise HTTPException(status_code=409, detail="取り消せる変更項目がありません。")
        values = {
            name: self._coerce(table.c[name], before_snapshot.get(name))
            for name in changed_names
        }
        if "updated_by" in table.c:
            values["updated_by"] = user.id
        if "updated_at" in table.c:
            values["updated_at"] = func.now()
        if "version" in table.c:
            values["version"] = table.c.version + 1
        try:
            if not self._update_row(table, clause, current, values):
                self.db.rollback()
                raise HTTPException(
                    status_code=409,
                    detail="この変更後に別の更新があります。最新の変更から順に取り消してください。",
                )
            after = self.db.execute(select(table).where(clause)).mappings().one()
            self._enforce_rules(managed, dict(after), self._changed_names(dict(current), dict(after)), user)
            changes = [(dict(current), dict(after))]
            correction = self.enforce_periods(managed, table, pk_names, changes, user, reason)
            self.track_violations(managed, table, pk_names, changes)
            log = self._audit(
                managed, after, "REVERT", dict(current), dict(after), user,
                request_id=f"revert:{audit_id}",
            )
            self.record_corrections(correction, [log])
            data_change_events.publish(self.db, managed.id, user.id)
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(
                status_code=409, detail="制約違反のため変更を取り消せませんでした。"
            ) from exc
        return {"ok": True, "reverted_audit_id": audit_id}

    def _audit(
        self, managed: ManagedTable, row, operation: str, before: dict | None,
        after: dict | None, user: User, request_id: str | None = None,
    ) -> AuditLog:
        pk_value = row.get("id")
        if not isinstance(pk_value, int):
            # The existing audit schema uses a bigint entity_id. A catalogue id keeps
            # the event attributable even for tables with string/composite keys.
            pk_value = managed.id
        clean = lambda data: None if data is None else {k: self._json_value(v) for k, v in data.items()}
        log = AuditLog(
            entity_type=f"data:{managed.schema_name}.{managed.physical_table_name}",
            entity_id=pk_value,
            operation=operation,
            before_data=clean(before),
            after_data=clean(after),
            changed_by=user.id,
            request_id=request_id,
        )
        self.db.add(log)
        return log
