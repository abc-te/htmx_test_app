from __future__ import annotations

import csv
import io
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.models.managed_table import ManagedTable
from app.models.user import User
from app.models.managed_column import ManagedColumn
from app.repositories.metadata_repository import ManagedColumnRepository, ManagedTableRepository
from app.services.audit_service import AuditService, serialize_row
from app.services.metadata_base import (
    LOCK_ERROR,
    ConflictError,
    FieldSpec,
    MetadataPermissionMixin,
    commit_with_integrity,
    normalize_form,
    validate_required_and_lengths,
)

TABLE_FIELDS = [
    FieldSpec("schema_name", "DBのスキーマ", required=True, max_length=128),
    FieldSpec("physical_table_name", "DBのテーブル名", required=True, max_length=128),
    FieldSpec("logical_table_name", "テーブル名（画面に表示）", required=True, max_length=255),
    FieldSpec("description", "テーブル概要", type="textarea"),
    FieldSpec("purpose", "利用目的", type="textarea"),
    FieldSpec("owner_department", "管理部署", max_length=255),
    FieldSpec("data_owner", "データ管理者", max_length=255),
    FieldSpec("source_system", "提供元システム", max_length=255),
    FieldSpec("update_frequency", "更新頻度", max_length=100),
    FieldSpec("related_systems", "関連システム", type="textarea"),
    FieldSpec("status", "状態", required=True, max_length=40),
    FieldSpec("remarks", "備考", type="textarea"),
    FieldSpec("is_active", "管理対象", type="checkbox"),
]

VALID_STATUSES = {"draft", "approved", "deprecated"}


@dataclass(frozen=True)
class TableRelation:
    source_table: ManagedTable
    source_column: ManagedColumn
    target_table: ManagedTable | None
    target_name: str
    target_column_name: str


class TableMetadataService(MetadataPermissionMixin):
    def __init__(self, db: Session):
        self.db = db
        self.repo = ManagedTableRepository(db)
        self.columns = ManagedColumnRepository(db)
        self.audit = AuditService(db)

    def list(self, user: User, keyword=None, schema_name=None, status=None, active="active"):
        self.ensure_can_view(user)
        return self.repo.search(keyword, schema_name, status, active)

    def get_or_404(self, table_id: int) -> ManagedTable | None:
        return self.repo.get(table_id)

    def list_relations(
        self, user: User, table: ManagedTable
    ) -> tuple[list[TableRelation], list[TableRelation]]:
        self.ensure_can_view(user)
        tables = self.repo.search(active="active")
        if all(row.id != table.id for row in tables):
            tables.append(table)

        by_qualified_name = {
            f"{row.schema_name}.{row.physical_table_name}": row for row in tables
        }
        by_physical_name: dict[str, list[ManagedTable]] = defaultdict(list)
        for row in tables:
            by_physical_name[row.physical_table_name].append(row)

        def resolve_target(source: ManagedTable, reference: str) -> ManagedTable | None:
            name = reference.strip()
            if not name:
                return None
            if "." in name:
                return by_qualified_name.get(name)
            same_schema = by_qualified_name.get(f"{source.schema_name}.{name}")
            if same_schema:
                return same_schema
            candidates = by_physical_name.get(name, [])
            return candidates[0] if len(candidates) == 1 else None

        outgoing: list[TableRelation] = []
        incoming: list[TableRelation] = []
        for column in self.columns.list_active_foreign_keys():
            source = column.table
            if not source or (source.id != table.id and not source.is_active):
                continue
            target_name = (column.foreign_table_name or "").strip()
            relation = TableRelation(
                source_table=source,
                source_column=column,
                target_table=resolve_target(source, target_name),
                target_name=target_name,
                target_column_name=(column.foreign_column_name or "").strip(),
            )
            if source.id == table.id:
                outgoing.append(relation)
            if relation.target_table and relation.target_table.id == table.id:
                incoming.append(relation)
        return outgoing, incoming

    def normalize(self, form: dict[str, Any]) -> dict[str, Any]:
        data = normalize_form(form, TABLE_FIELDS)
        data["status"] = data.get("status") or "draft"
        return data

    def validate(self, data: dict[str, Any], row_id: int | None = None) -> dict[str, str]:
        errors = validate_required_and_lengths(data, TABLE_FIELDS)
        if data.get("status") not in VALID_STATUSES:
            errors["status"] = "状態が正しくありません。"
        if data.get("schema_name") and data.get("physical_table_name"):
            existing = self.repo.get_by_identity(data["schema_name"], data["physical_table_name"])
            if existing and existing.id != row_id:
                errors["physical_table_name"] = "このDBのテーブル名は既に使用されています。"
        return errors

    def create(self, user: User, form: dict[str, Any]):
        self.ensure_can_edit(user)
        data = self.normalize(form)
        errors = self.validate(data)
        if errors:
            return None, errors
        row = ManagedTable(**data, created_by=user.id, updated_by=user.id, version=1)
        self.repo.add(row)
        self.db.flush()
        self.audit.record("managed_table", row.id, "INSERT", None, serialize_row(row), user.id)
        integrity = commit_with_integrity(
            self.db, {"physical_table_name": "このDBのテーブル名は既に使用されています。"}
        )
        return (None, integrity) if integrity else (row, {})

    def update(self, user: User, table_id: int, form: dict[str, Any]):
        self.ensure_can_edit(user)
        row = self.repo.get(table_id)
        if not row:
            return None, {"_global": "対象データが見つかりません。"}
        if int(form.get("version", 0) or 0) != row.version:
            return row, {"_global": LOCK_ERROR}
        data = self.normalize(form)
        errors = self.validate(data, row.id)
        if errors:
            return row, errors
        before = serialize_row(row)
        for key, value in data.items():
            setattr(row, key, value)
        row.updated_by = user.id
        row.version += 1
        self.db.flush()
        self.audit.record("managed_table", row.id, "UPDATE", before, serialize_row(row), user.id)
        integrity = commit_with_integrity(
            self.db, {"physical_table_name": "このDBのテーブル名は既に使用されています。"}
        )
        return (row, integrity) if integrity else (row, {})

    def disable(self, user: User, table_id: int, version: int | None):
        self.ensure_can_edit(user)
        row = self.repo.get(table_id)
        if not row:
            return None
        if version != row.version:
            raise ConflictError(LOCK_ERROR)
        before = serialize_row(row)
        row.is_active = False
        row.updated_by = user.id
        row.version += 1
        self.audit.record("managed_table", row.id, "DISABLE", before, serialize_row(row), user.id)
        self.db.commit()
        return row

    def export_csv(self, user: User, keyword=None, schema_name=None, status=None, active="active") -> str:
        rows = self.list(user, keyword, schema_name, status, active)
        output = io.StringIO()
        headers = [field.name for field in TABLE_FIELDS]
        writer = csv.writer(output)
        writer.writerow(headers)
        for row in rows:
            writer.writerow([getattr(row, name) for name in headers])
        return "\ufeff" + output.getvalue()

    def import_csv(self, user: User, content: bytes):
        self.ensure_can_import(user)
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
        pending = []
        errors = []
        for line, item in enumerate(reader, start=2):
            data = self.normalize(item)
            existing = self.repo.get_by_identity(data.get("schema_name") or "", data.get("physical_table_name") or "")
            row_errors = self.validate(data, existing.id if existing else None)
            if row_errors:
                errors.append({"line": line, "errors": row_errors})
            pending.append((data, existing))
        if errors:
            return 0, errors
        count = 0
        for data, existing in pending:
            if existing:
                before = serialize_row(existing)
                for key, value in data.items():
                    setattr(existing, key, value)
                existing.updated_by = user.id
                existing.version += 1
                self.audit.record("managed_table", existing.id, "IMPORT", before, serialize_row(existing), user.id)
            else:
                row = ManagedTable(**data, created_by=user.id, updated_by=user.id, version=1)
                self.repo.add(row)
                self.db.flush()
                self.audit.record("managed_table", row.id, "IMPORT", None, serialize_row(row), user.id)
            count += 1
        self.db.commit()
        return count, []
