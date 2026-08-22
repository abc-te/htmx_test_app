from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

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

from app.models.audit_log import AuditLog
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.user import User
from app.services.data_permission_service import DataPermissionService
from app.services.formula_engine import FormulaError, evaluate_formula, lookup_specs, parse_formula
from app.services.data_change_events import data_change_events


SYSTEM_WRITE_COLUMNS = {"created_at", "created_by", "updated_at", "updated_by", "version"}


class DataEditorService:
    """Safely exposes only tables registered in the metadata catalogue."""

    def __init__(self, db: Session):
        self.db = db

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
        try:
            return Table(
                managed.physical_table_name,
                MetaData(),
                schema=self._schema(managed.schema_name),
                # Reuse the Session connection already checked out by
                # _managed_table(). Using the Engine here checks out a second
                # connection per request and can exhaust the pool during scroll.
                autoload_with=self.db.connection(),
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
                and (c.column_kind == "calculated" or c.physical_column_name in actual)
            ],
            key=lambda c: (c.sort_order is None, c.sort_order or 0, c.id),
        )

    @staticmethod
    def _json_value(value: Any) -> Any:
        if isinstance(value, (datetime, date)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return str(value)
        return value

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
            is_text = isinstance(column.type, (String, Text))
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
                elif operator == "contains" and is_text:
                    condition = column.ilike(f"%{self._escaped_like(value)}%", escape="\\")
                elif operator == "starts_with" and is_text:
                    condition = column.ilike(f"{self._escaped_like(value)}%", escape="\\")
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
        inspector = inspect(self.db.bind)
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
        active: str = "active", user: User | None = None, filters: str | None = None,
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
        select_names = list(dict.fromkeys(names + pk_names + (["version"] if "version" in table.c else [])))
        conditions = []
        if "is_active" in table.c:
            if active == "active":
                conditions.append(table.c.is_active.is_(True))
            elif active == "inactive":
                conditions.append(table.c.is_active.is_(False))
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
        lookup, lookup_maps = self._lookup_resolver(raw_rows, visible_columns)
        calculated_rows = [self._with_calculations(row, visible_columns, lookup) for row in raw_rows]
        returned_names = visible_names | set(pk_names) | ({"version"} if "version" in table.c else set())
        rows = [{name: value for name, value in row.items() if name in returned_names} for row in calculated_rows]
        result = {
            "rows": rows,
            "lookup_maps": lookup_maps,
            "page": page,
            "page_size": page_size,
        }
        if include_total:
            result["total"] = total
        if include_metadata:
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
                        )
                        for column in visible_columns
                    ],
                    "primary_keys": pk_names,
                    "active": active,
                    "supports_restore": "is_active" in table.c,
                    "can_edit": can_edit,
                    "filters": normalized_filters,
                }
            )
        return result

    def _column_payload(
        self, metadata: ManagedColumn, column, pk_names: list[str], permission_editable: bool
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
        options_truncated = False
        if not options and column is not None and metadata.is_foreign_key:
            options, options_truncated = self._foreign_options(metadata)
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
        }

    def _foreign_options(self, metadata: ManagedColumn) -> tuple[list[dict[str, Any]], bool]:
        target_name = (metadata.foreign_table_name or "").split(".")[-1]
        key_name = metadata.foreign_column_name or ""
        target = self.db.scalars(
            select(ManagedTable).where(
                ManagedTable.physical_table_name == target_name,
                ManagedTable.is_active.is_(True),
            )
        ).first()
        if target is None:
            return [], False
        target_table = self._physical_table(target)
        if key_name not in target_table.c:
            return [], False
        label_name = "name" if "name" in target_table.c else key_name
        stmt = select(target_table.c[key_name], target_table.c[label_name]).order_by(
            target_table.c[key_name]
        )
        if "is_active" in target_table.c:
            stmt = stmt.where(target_table.c.is_active.is_(True))
        rows = self.db.execute(stmt.limit(1001)).all()
        return (
            [
                {"value": self._json_value(row[0]), "label": self._json_value(row[1])}
                for row in rows[:1000]
            ],
            len(rows) > 1000,
        )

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

    def _lookup_resolver(self, rows: list[dict[str, Any]], columns: list[ManagedColumn]):
        cache: dict[tuple[str, str, str], dict[Any, Any]] = {}
        for metadata in columns:
            if metadata.column_kind != "calculated" or not metadata.calculation_formula:
                continue
            try:
                specs = lookup_specs(metadata.calculation_formula)
            except FormulaError:
                continue
            for spec in specs:
                cache_key = (spec.table_name, spec.key_column, spec.result_column)
                if cache_key in cache:
                    continue
                target_name = spec.table_name.split(".")[-1]
                target = self.db.scalars(
                    select(ManagedTable).where(
                        ManagedTable.physical_table_name == target_name,
                        ManagedTable.is_active.is_(True),
                    )
                ).first()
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
                str(item_key): self._json_value(item_value) for item_key, item_value in values.items()
            }
            for key, values in cache.items()
        }
        return resolve, payload

    def _coerce(self, column, value: Any) -> Any:
        if value == "" or value is None:
            if not column.nullable and not column.default and not column.server_default:
                raise ValueError("必須項目です。")
            return None
        try:
            if isinstance(column.type, Boolean):
                if isinstance(value, bool):
                    return value
                normalized = str(value).lower()
                if normalized not in {"true", "false", "1", "0"}:
                    raise ValueError("true または false を指定してください。")
                return normalized in {"true", "1"}
            if isinstance(column.type, Integer):
                return int(value)
            if isinstance(column.type, Numeric):
                return Decimal(str(value))
            if isinstance(column.type, DateTime):
                return datetime.fromisoformat(str(value))
            if isinstance(column.type, Date):
                return date.fromisoformat(str(value))
            text = str(value).strip()
            max_length = getattr(column.type, "length", None)
            if max_length and len(text) > max_length:
                raise ValueError(f"{max_length}文字以内で入力してください。")
            return text
        except (TypeError, ValueError, InvalidOperation) as exc:
            if isinstance(exc, ValueError) and str(exc).endswith("してください。"):
                raise
            raise ValueError("データ型が正しくありません。") from exc

    def _write_values(
        self, table: Table, columns: list[ManagedColumn], values: dict[str, Any],
        editable_names: set[str] | None = None,
    ) -> dict[str, Any]:
        allowed_metadata = {
            metadata.physical_column_name: metadata
            for metadata in columns
            if metadata.column_kind != "calculated"
            and metadata.physical_column_name not in SYSTEM_WRITE_COLUMNS
        }
        if editable_names is not None:
            allowed_metadata = {
                name: metadata for name, metadata in allowed_metadata.items()
                if name in editable_names
            }
        unknown = set(values) - set(allowed_metadata)
        if unknown:
            raise HTTPException(status_code=400, detail=f"編集できない列が含まれます: {', '.join(sorted(unknown))}")
        result = {}
        errors = {}
        for name, value in values.items():
            try:
                metadata = allowed_metadata[name]
                coerced = self._coerce(table.c[name], value)
                self._validate_metadata_value(metadata, coerced)
                result[name] = coerced
            except ValueError as exc:
                errors[name] = str(exc)
        if errors:
            raise HTTPException(status_code=422, detail={"message": "入力内容を確認してください。", "fields": errors})
        return result

    def _validate_metadata_value(self, metadata: ManagedColumn, value: Any) -> None:
        if value in (None, ""):
            return
        representative_values = {
            option.value for option in metadata.representative_values if option.is_active
        }
        if representative_values and str(value) not in representative_values:
            raise ValueError("登録されている選択肢から選んでください。")
        input_format = (metadata.input_format or "").strip().lower()
        if input_format in {"email", "メール", "メールアドレス"}:
            if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", str(value)):
                raise ValueError("メールアドレスの形式で入力してください。")
        value_range = (metadata.value_range or "").strip()
        if value_range and not representative_values:
            numeric_range = re.fullmatch(
                r"\s*(-?\d+(?:\.\d+)?)\s*-\s*(-?\d+(?:\.\d+)?)\s*", value_range
            )
            if numeric_range:
                numeric_value = Decimal(str(value))
                minimum, maximum = map(Decimal, numeric_range.groups())
                if not minimum <= numeric_value <= maximum:
                    raise ValueError(f"{minimum}から{maximum}の範囲で入力してください。")
            elif "/" in value_range:
                allowed_values = {item.strip() for item in value_range.split("/") if item.strip()}
                if allowed_values and str(value) not in allowed_values:
                    raise ValueError("指定された値域から選んでください。")
        if metadata.is_foreign_key:
            target_name = (metadata.foreign_table_name or "").split(".")[-1]
            key_name = metadata.foreign_column_name or ""
            target = self.db.scalars(
                select(ManagedTable).where(
                    ManagedTable.physical_table_name == target_name,
                    ManagedTable.is_active.is_(True),
                )
            ).first()
            if target is None:
                raise ValueError("参照先テーブルが見つかりません。")
            target_table = self._physical_table(target)
            if key_name not in target_table.c:
                raise ValueError("参照先の列が見つかりません。")
            conditions = [target_table.c[key_name] == value]
            if "is_active" in target_table.c:
                conditions.append(target_table.c.is_active.is_(True))
            exists = self.db.scalar(select(func.count()).select_from(target_table).where(*conditions))
            if not exists:
                raise ValueError("有効な参照先データを選んでください。")

    @staticmethod
    def _key_clause(table: Table, pk_names: list[str], key: dict[str, Any]):
        if set(key) != set(pk_names):
            raise HTTPException(status_code=400, detail="主キーが正しくありません。")
        return and_(*(table.c[name] == key[name] for name in pk_names))

    def export_csv(
        self, table_id: int, user: User, keyword: str | None = None,
        active: str = "active", filters: str | None = None,
    ) -> str:
        managed, table, columns, pk_names = self.describe(table_id)
        permission = DataPermissionService(self.db).get(user, table_id)
        visible_names = DataPermissionService.visible_names(
            user, permission, [column.physical_column_name for column in columns]
        )
        columns = [column for column in columns if column.physical_column_name in visible_names]
        physical_columns = [column for column in columns if column.column_kind != "calculated"]
        physical_names = [column.physical_column_name for column in physical_columns]
        select_names = list(
            dict.fromkeys(physical_names + pk_names + (["version"] if "version" in table.c else []))
        )
        conditions = []
        if "is_active" in table.c:
            if active == "active":
                conditions.append(table.c.is_active.is_(True))
            elif active == "inactive":
                conditions.append(table.c.is_active.is_(False))
        keyword = (keyword or "").strip()
        if keyword:
            searchable = [
                cast(table.c[name], String).ilike(f"%{keyword}%")
                for name in physical_names
                if isinstance(table.c[name].type, (String, Text))
            ]
            if searchable:
                conditions.append(or_(*searchable))
        filter_conditions, _ = self._column_filter_conditions(table, visible_names, filters)
        conditions.extend(filter_conditions)
        stmt = select(*(table.c[name] for name in select_names)).order_by(
            *(table.c[name] for name in pk_names)
        )
        if conditions:
            stmt = stmt.where(*conditions)
        raw_rows = [dict(row._mapping) for row in self.db.execute(stmt)]
        lookup, _ = self._lookup_resolver(raw_rows, columns)
        rows = [self._with_calculations(row, columns, lookup) for row in raw_rows]
        headers = [column.physical_column_name for column in columns]
        if "version" in table.c and "version" not in headers:
            headers.append("version")
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row.get(name) for name in headers})
        return "\ufeff" + output.getvalue()

    def import_csv(
        self,
        table_id: int,
        content: bytes,
        user: User,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        managed, table, columns, pk_names = self.describe(table_id)
        permission = DataPermissionService(self.db).get(user, table_id)
        if not DataPermissionService.can_edit(user, permission):
            raise HTTPException(status_code=403, detail="このテーブルを編集する権限がありません。")
        all_names = [column.physical_column_name for column in columns]
        visible_names = DataPermissionService.visible_names(user, permission, all_names)
        editable_permission_names = DataPermissionService.editable_names(user, permission, all_names)
        columns = [column for column in columns if column.physical_column_name in visible_names]
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=400, detail="CSVはUTF-8で保存してください。") from exc
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise HTTPException(status_code=400, detail="CSVヘッダーがありません。")
        physical_metadata = {
            column.physical_column_name: column
            for column in columns
            if column.column_kind != "calculated"
        }
        calculated_names = {
            column.physical_column_name for column in columns if column.column_kind == "calculated"
        }
        allowed_headers = set(physical_metadata) | calculated_names | set(pk_names) | {"version"}
        unknown_headers = set(reader.fieldnames) - allowed_headers
        if unknown_headers:
            raise HTTPException(
                status_code=400,
                detail="未定義の列が含まれます: " + ", ".join(sorted(unknown_headers)),
            )
        editable_names = {
            name
            for name in physical_metadata
            if name not in SYSTEM_WRITE_COLUMNS and name not in pk_names
        } & editable_permission_names
        actions = []
        errors = []
        for line, raw in enumerate(reader, start=2):
            if line > 5001:
                errors.append({"line": line, "message": "一度に取り込めるのは5000行までです。"})
                break
            if not any(value not in (None, "") for value in raw.values()):
                continue
            key_values = {name: raw.get(name) for name in pk_names}
            has_any_key = any(value not in (None, "") for value in key_values.values())
            has_all_keys = all(value not in (None, "") for value in key_values.values())
            if has_any_key and not has_all_keys:
                errors.append({"line": line, "message": "主キーをすべて指定してください。"})
                continue
            try:
                key = (
                    {name: self._coerce(table.c[name], key_values[name]) for name in pk_names}
                    if has_all_keys
                    else None
                )
                values = self._write_values(
                    table,
                    columns,
                    {name: raw.get(name) for name in editable_names if name in reader.fieldnames},
                    editable_permission_names,
                )
                if key is None:
                    missing = [
                        name
                        for name in editable_names
                        if not table.c[name].nullable
                        and table.c[name].default is None
                        and table.c[name].server_default is None
                        and values.get(name) in (None, "")
                    ]
                    if missing:
                        raise HTTPException(
                            status_code=422,
                            detail={
                                "message": "必須項目が不足しています。",
                                "fields": {name: "必須項目です。" for name in missing},
                            },
                        )
                    actions.append({"line": line, "kind": "insert", "values": values})
                else:
                    clause = self._key_clause(table, pk_names, key)
                    before = self.db.execute(select(table).where(clause)).mappings().one_or_none()
                    if before is None:
                        raise HTTPException(status_code=422, detail="更新対象の行が見つかりません。")
                    submitted_version = int(raw.get("version") or 0) if "version" in table.c else None
                    if "version" in table.c and submitted_version != before["version"]:
                        raise HTTPException(
                            status_code=409,
                            detail="他の利用者が更新しています。CSVを再出力してください。",
                        )
                    actions.append(
                        {
                            "line": line,
                            "kind": "update",
                            "key": key,
                            "values": values,
                            "before": dict(before),
                        }
                    )
            except (HTTPException, ValueError) as exc:
                detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
                if isinstance(detail, dict):
                    errors.append(
                        {
                            "line": line,
                            "message": detail.get("message", "入力エラー"),
                            "fields": detail.get("fields", {}),
                        }
                    )
                else:
                    errors.append({"line": line, "message": str(detail)})
        insert_count = sum(action["kind"] == "insert" for action in actions)
        update_count = sum(action["kind"] == "update" for action in actions)
        result = {
            "dry_run": dry_run,
            "applied": False,
            "valid_count": len(actions),
            "insert_count": insert_count,
            "update_count": update_count,
            "errors": errors,
        }
        if errors or dry_run:
            return result
        current_line = None
        try:
            for action in actions:
                current_line = action["line"]
                values = dict(action["values"])
                if action["kind"] == "insert":
                    for name, value in {
                        "created_by": user.id,
                        "updated_by": user.id,
                        "version": 1,
                    }.items():
                        if name in table.c:
                            values[name] = value
                    inserted = self.db.execute(table.insert().values(**values))
                    key = dict(zip(pk_names, inserted.inserted_primary_key, strict=True))
                    after = self.db.execute(
                        select(table).where(self._key_clause(table, pk_names, key))
                    ).mappings().one()
                    self._audit(managed, after, "IMPORT", None, dict(after), user)
                else:
                    clause = self._key_clause(table, pk_names, action["key"])
                    if "updated_by" in table.c:
                        values["updated_by"] = user.id
                    if "updated_at" in table.c:
                        values["updated_at"] = func.now()
                    if "version" in table.c:
                        values["version"] = table.c.version + 1
                    self.db.execute(update(table).where(clause).values(**values))
                    after = self.db.execute(select(table).where(clause)).mappings().one()
                    self._audit(
                        managed, after, "IMPORT", action["before"], dict(after), user
                    )
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            result["errors"] = [
                {
                    "line": current_line,
                    "message": "一意制約または関連データの制約に違反したため、全件を取り消しました。",
                }
            ]
            return result
        result["applied"] = True
        data_change_events.publish(managed.id, user.id)
        return result

    def create(self, table_id: int, values: dict[str, Any], user: User) -> dict[str, Any]:
        managed, table, columns, pk_names = self.describe(table_id)
        permission = DataPermissionService(self.db).get(user, table_id)
        if not DataPermissionService.can_edit(user, permission):
            raise HTTPException(status_code=403, detail="このテーブルを編集する権限がありません。")
        editable_names = DataPermissionService.editable_names(
            user, permission, [column.physical_column_name for column in columns]
        ) - set(pk_names)
        data = self._write_values(table, columns, values, editable_names)
        for name, value in {"created_by": user.id, "updated_by": user.id, "version": 1}.items():
            if name in table.c:
                data[name] = value
        try:
            result = self.db.execute(table.insert().values(**data))
            key_values = list(result.inserted_primary_key)
            key = dict(zip(pk_names, key_values, strict=True))
            row = self.db.execute(select(table).where(self._key_clause(table, pk_names, key))).mappings().one()
            self._audit(managed, row, "INSERT", None, dict(row), user)
            self.db.commit()
            data_change_events.publish(managed.id, user.id)
            lookup, _ = self._lookup_resolver([dict(row)], columns)
            result = self._with_calculations(dict(row), columns, lookup)
            visible = DataPermissionService.visible_names(
                user, permission, [column.physical_column_name for column in columns]
            ) | set(pk_names) | ({"version"} if "version" in table.c else set())
            return {name: value for name, value in result.items() if name in visible}
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(status_code=409, detail="一意制約または関連データの制約に違反しています。") from exc

    def update(self, table_id: int, key: dict[str, Any], values: dict[str, Any], version: int | None, user: User) -> dict[str, Any]:
        managed, table, columns, pk_names = self.describe(table_id)
        permission = DataPermissionService(self.db).get(user, table_id)
        if not DataPermissionService.can_edit(user, permission):
            raise HTTPException(status_code=403, detail="このテーブルを編集する権限がありません。")
        clause = self._key_clause(table, pk_names, key)
        before = self.db.execute(select(table).where(clause)).mappings().one_or_none()
        if before is None:
            raise HTTPException(status_code=404, detail="対象行が見つかりません。")
        if "version" in table.c and version != before["version"]:
            raise HTTPException(status_code=409, detail="他の利用者が更新しました。再読み込みしてください。")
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
            self.db.execute(update(table).where(clause).values(**data))
            after = self.db.execute(select(table).where(clause)).mappings().one()
            self._audit(managed, after, "UPDATE", dict(before), dict(after), user)
            self.db.commit()
            data_change_events.publish(managed.id, user.id)
            lookup, _ = self._lookup_resolver([dict(after)], columns)
            result = self._with_calculations(dict(after), columns, lookup)
            visible = DataPermissionService.visible_names(
                user, permission, [column.physical_column_name for column in columns]
            ) | set(pk_names) | ({"version"} if "version" in table.c else set())
            return {name: value for name, value in result.items() if name in visible}
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(status_code=409, detail="一意制約または関連データの制約に違反しています。") from exc

    def disable(self, table_id: int, key: dict[str, Any], version: int | None, user: User) -> None:
        managed, table, _, pk_names = self.describe(table_id)
        permission = DataPermissionService(self.db).get(user, table_id)
        if not DataPermissionService.can_edit(user, permission):
            raise HTTPException(status_code=403, detail="このテーブルを編集する権限がありません。")
        if "is_active" not in table.c:
            raise HTTPException(status_code=409, detail="このテーブルは無効化列を持たないため削除できません。")
        clause = self._key_clause(table, pk_names, key)
        before = self.db.execute(select(table).where(clause)).mappings().one_or_none()
        if before is None:
            raise HTTPException(status_code=404, detail="対象行が見つかりません。")
        if "version" in table.c and version != before["version"]:
            raise HTTPException(status_code=409, detail="他の利用者が更新しました。再読み込みしてください。")
        values: dict[str, Any] = {"is_active": False}
        if "updated_by" in table.c:
            values["updated_by"] = user.id
        if "updated_at" in table.c:
            values["updated_at"] = func.now()
        if "version" in table.c:
            values["version"] = table.c.version + 1
        self.db.execute(update(table).where(clause).values(**values))
        after = self.db.execute(select(table).where(clause)).mappings().one()
        self._audit(managed, after, "DISABLE", dict(before), dict(after), user)
        self.db.commit()
        data_change_events.publish(managed.id, user.id)

    def restore(self, table_id: int, key: dict[str, Any], version: int | None, user: User) -> dict[str, Any]:
        managed, table, columns, pk_names = self.describe(table_id)
        permission = DataPermissionService(self.db).get(user, table_id)
        if not DataPermissionService.can_edit(user, permission):
            raise HTTPException(status_code=403, detail="このテーブルを編集する権限がありません。")
        if "is_active" not in table.c:
            raise HTTPException(status_code=409, detail="このテーブルは復元に対応していません。")
        clause = self._key_clause(table, pk_names, key)
        before = self.db.execute(select(table).where(clause)).mappings().one_or_none()
        if before is None:
            raise HTTPException(status_code=404, detail="対象行が見つかりません。")
        if before["is_active"]:
            raise HTTPException(status_code=409, detail="対象行はすでに有効です。")
        if "version" in table.c and version != before["version"]:
            raise HTTPException(status_code=409, detail="他の利用者が更新しました。再読み込みしてください。")
        values: dict[str, Any] = {"is_active": True}
        if "updated_by" in table.c:
            values["updated_by"] = user.id
        if "updated_at" in table.c:
            values["updated_at"] = func.now()
        if "version" in table.c:
            values["version"] = table.c.version + 1
        self.db.execute(update(table).where(clause).values(**values))
        after = self.db.execute(select(table).where(clause)).mappings().one()
        self._audit(managed, after, "RESTORE", dict(before), dict(after), user)
        self.db.commit()
        data_change_events.publish(managed.id, user.id)
        lookup, _ = self._lookup_resolver([dict(after)], columns)
        result = self._with_calculations(dict(after), columns, lookup)
        visible = DataPermissionService.visible_names(
            user, permission, [column.physical_column_name for column in columns]
        ) | set(pk_names) | ({"version"} if "version" in table.c else set())
        return {name: value for name, value in result.items() if name in visible}

    def revert_audit(self, audit_id: int, user: User) -> dict[str, Any]:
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
        current = self.db.execute(select(table).where(clause)).mappings().one_or_none()
        if current is None:
            raise HTTPException(status_code=409, detail="対象データが存在しないため取り消せません。")
        if "version" in table.c and after_snapshot.get("version") != current["version"]:
            raise HTTPException(
                status_code=409,
                detail="この変更後に別の更新があります。最新の変更から順に取り消してください。",
            )

        if log.operation == "INSERT" or (log.operation == "IMPORT" and not log.before_data):
            if "is_active" not in table.c:
                raise HTTPException(status_code=409, detail="登録履歴は無効化列がないため取り消せません。")
            values: dict[str, Any] = {"is_active": False}
        else:
            changed_names = {
                name
                for name in set(before_snapshot) | set(after_snapshot)
                if name in table.c
                and name not in pk_names
                and name not in SYSTEM_WRITE_COLUMNS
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
            self.db.execute(update(table).where(clause).values(**values))
            after = self.db.execute(select(table).where(clause)).mappings().one()
            self._audit(
                managed, after, "REVERT", dict(current), dict(after), user,
                request_id=f"revert:{audit_id}",
            )
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(
                status_code=409, detail="制約違反のため変更を取り消せませんでした。"
            ) from exc
        data_change_events.publish(managed.id, user.id)
        return {"ok": True, "reverted_audit_id": audit_id}

    def _audit(
        self, managed: ManagedTable, row, operation: str, before: dict | None,
        after: dict | None, user: User, request_id: str | None = None,
    ) -> None:
        pk_value = row.get("id")
        if not isinstance(pk_value, int):
            # The existing audit schema uses a bigint entity_id. A catalogue id keeps
            # the event attributable even for tables with string/composite keys.
            pk_value = managed.id
        clean = lambda data: None if data is None else {k: self._json_value(v) for k, v in data.items()}
        self.db.add(
            AuditLog(
                entity_type=f"data:{managed.schema_name}.{managed.physical_table_name}",
                entity_id=pk_value,
                operation=operation,
                before_data=clean(before),
                after_data=clean(after),
                changed_by=user.id,
                request_id=request_id,
            )
        )
