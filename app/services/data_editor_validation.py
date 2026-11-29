from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
import re
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Boolean, Date, DateTime, Integer, Numeric, Table, Time, Uuid, select

from app.models.managed_column import ManagedColumn
from app.services.data_editor_constants import SYSTEM_WRITE_COLUMNS
from app.services.data_editor_rules import resolve_managed_table

REFERENCE_CHUNK_SIZE = 500


def chunks(items: list, size: int):
    for start in range(0, len(items), size):
        yield items[start:start + size]


class DataEditorValidationMixin:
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
            if isinstance(column.type, Time):
                return time.fromisoformat(str(value))
            if isinstance(column.type, Uuid):
                return UUID(str(value))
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
        if metadata.is_foreign_key and not self._reference_exists(metadata, value):
            raise ValueError("存在する参照先データを選んでください。")

    def _reference_column(self, metadata: ManagedColumn):
        key_name = metadata.foreign_column_name or ""
        target = resolve_managed_table(
            self.db, metadata.foreign_table_name or "", metadata.table.schema_name
        )
        if target is None:
            raise ValueError("参照先テーブルが見つかりません。")
        target_table = self._physical_table(target)
        if key_name not in target_table.c:
            raise ValueError("参照先の列が見つかりません。")
        return target_table.c[key_name]

    def _reference_exists(self, metadata: ManagedColumn, value: Any) -> bool:
        """参照先に値があるか。保存までの間に消されないよう、参照先の行を共有ロックする。"""
        found, missing = self._known_references.get(metadata.id, (set(), set()))
        if value in found:
            return True
        if value in missing:
            return False
        column = self._reference_column(metadata)
        exists = self.db.execute(
            select(column).where(column == value).limit(1).with_for_update(read=True)
        ).first() is not None
        if metadata.id in self._known_references:
            (found if exists else missing).add(value)
        return exists

    def _preload_references(self, table: Table, columns: list[ManagedColumn], rows: list[dict[str, Any]]) -> None:
        """CSVの参照先の値を、行ごとではなくまとめて確認し、共有ロックする。"""
        for metadata in columns:
            name = metadata.physical_column_name
            if not metadata.is_foreign_key or metadata.column_kind == "calculated" or name not in table.c:
                continue
            values = set()
            for row in rows:
                try:
                    value = self._coerce(table.c[name], row.get(name))
                except ValueError:
                    continue
                if value not in (None, ""):
                    values.add(value)
            try:
                column = self._reference_column(metadata)
            except ValueError:
                # 行ごとの検証で、同じエラーを示す。
                continue
            found: set[Any] = set()
            # ロックの順序をそろえ、デッドロックを起こりにくくする。
            for chunk in chunks(sorted(values, key=str), REFERENCE_CHUNK_SIZE):
                found.update(
                    self.db.scalars(
                        select(column).where(column.in_(chunk)).order_by(column).with_for_update(read=True)
                    )
                )
            self._known_references[metadata.id] = (found, set())


