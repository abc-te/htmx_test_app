from typing import Any

from sqlalchemy.orm import Session

from app.models.representative_value import RepresentativeValue
from app.models.user import User
from app.repositories.metadata_repository import ManagedColumnRepository, RepresentativeValueRepository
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

VALUE_FIELDS = [
    FieldSpec("value", "値", required=True, max_length=255),
    FieldSpec("label", "表示名", max_length=255),
    FieldSpec("description", "意味", type="textarea"),
    FieldSpec("usage_condition", "利用条件", type="textarea"),
    FieldSpec("remarks", "備考", type="textarea"),
    FieldSpec("sort_order", "表示順", type="number"),
    FieldSpec("is_active", "有効", type="checkbox"),
]


class RepresentativeValueService(MetadataPermissionMixin):
    def __init__(self, db: Session):
        self.db = db
        self.repo = RepresentativeValueRepository(db)
        self.columns = ManagedColumnRepository(db)
        self.audit = AuditService(db)

    def list(self, user: User, column_id: int, active="active"):
        self.ensure_can_view(user)
        return self.repo.list_by_column(column_id, active)

    def normalize(self, form: dict[str, Any]) -> dict[str, Any]:
        return normalize_form(form, VALUE_FIELDS)

    def validate(self, column_id: int, data: dict[str, Any], row_id: int | None = None) -> dict[str, str]:
        errors = validate_required_and_lengths(data, VALUE_FIELDS)
        if not self.columns.get(column_id):
            errors["_global"] = "対象列が見つかりません。"
        if data.get("value"):
            existing = self.repo.get_by_identity(column_id, data["value"])
            if existing and existing.id != row_id:
                errors["value"] = "同じ値は既に候補として登録されています。"
        return errors

    def create(self, user: User, column_id: int, form: dict[str, Any]):
        self.ensure_can_edit(user)
        data = self.normalize(form)
        errors = self.validate(column_id, data)
        if errors:
            return None, errors
        row = RepresentativeValue(**data, column_id=column_id, created_by=user.id, updated_by=user.id, version=1)
        self.repo.add(row)
        self.db.flush()
        self.audit.record("representative_value", row.id, "INSERT", None, serialize_row(row), user.id)
        integrity = commit_with_integrity(self.db, {"value": "同じ値は既に候補として登録されています。"})
        return (None, integrity) if integrity else (row, {})

    def update(self, user: User, column_id: int, value_id: int, form: dict[str, Any]):
        self.ensure_can_edit(user)
        row = self.repo.get(value_id)
        if not row or row.column_id != column_id:
            return None, {"_global": "対象データが見つかりません。"}
        if int(form.get("version", 0) or 0) != row.version:
            return row, {"_global": LOCK_ERROR}
        data = self.normalize(form)
        errors = self.validate(column_id, data, row.id)
        if errors:
            return row, errors
        before = serialize_row(row)
        for key, value in data.items():
            setattr(row, key, value)
        row.updated_by = user.id
        row.version += 1
        self.db.flush()
        self.audit.record("representative_value", row.id, "UPDATE", before, serialize_row(row), user.id)
        integrity = commit_with_integrity(self.db, {"value": "同じ値は既に候補として登録されています。"})
        return (row, integrity) if integrity else (row, {})

    def disable(self, user: User, column_id: int, value_id: int, version: int | None):
        self.ensure_can_edit(user)
        row = self.repo.get(value_id)
        if not row or row.column_id != column_id:
            return None
        if version != row.version:
            raise ConflictError(LOCK_ERROR)
        before = serialize_row(row)
        row.is_active = False
        row.updated_by = user.id
        row.version += 1
        self.audit.record("representative_value", row.id, "DISABLE", before, serialize_row(row), user.id)
        self.db.commit()
        return row
