from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.master_configs.base import MasterConfig
from app.models.user import User
from app.repositories.master_repository import MasterRepository
from app.services.audit_service import AuditService, serialize_row

LOCK_ERROR = "他のユーザーによって更新されています。画面を再読み込みしてから再度編集してください。"


@dataclass
class ValidationResult:
    ok: bool
    errors: dict[str, str]


class MasterService:
    def __init__(self, db: Session, config: MasterConfig):
        self.db = db
        self.config = config
        self.repo = MasterRepository(db, config)
        self.audit = AuditService(db)

    def ensure_can_view(self, user: User) -> None:
        if user.role not in {"admin", "editor", "viewer"}:
            raise PermissionError("権限がありません。")

    def ensure_can_edit(self, user: User) -> None:
        if user.role not in {"admin", "editor"}:
            raise PermissionError("権限がありません。")

    def ensure_can_import(self, user: User) -> None:
        if user.role != "admin":
            raise PermissionError("権限がありません。")

    def list_rows(self, user: User, keyword: str | None, active: str, page: int = 1) -> tuple[list[Any], int]:
        self.ensure_can_view(user)
        return self.repo.search(keyword=keyword, active=active, offset=(page - 1) * 50, limit=50)

    def validate(self, data: dict[str, Any], row_id: int | None = None) -> ValidationResult:
        errors: dict[str, str] = {}
        for column in self.config.editable_columns:
            value = data.get(column.name)
            if column.type == "checkbox":
                continue
            if column.required and (value is None or str(value).strip() == ""):
                errors[column.name] = "必須項目です。"
            if column.max_length and value and len(str(value)) > column.max_length:
                errors[column.name] = f"{column.max_length}文字以内で入力してください。"
        code = str(data.get("code", "")).strip()
        existing = self.repo.get_by_code(code) if code else None
        if existing and existing.id != row_id:
            errors["code"] = "このコードは既に使用されています。"
        return ValidationResult(ok=not errors, errors=errors)

    def normalize(self, form: dict[str, Any]) -> dict[str, Any]:
        data = {}
        for column in self.config.editable_columns:
            if column.type == "checkbox":
                data[column.name] = form.get(column.name) in {"on", "true", "1", True}
            elif column.type == "number":
                raw = form.get(column.name)
                data[column.name] = int(raw) if raw not in (None, "") else None
            else:
                raw = form.get(column.name)
                data[column.name] = str(raw).strip() if raw not in (None, "") else None
        return data

    def create(self, user: User, form: dict[str, Any]) -> tuple[Any | None, dict[str, str]]:
        self.ensure_can_edit(user)
        data = self.normalize(form)
        validation = self.validate(data)
        if not validation.ok:
            return None, validation.errors
        row = self.config.model(**data, created_by=user.id, updated_by=user.id, version=1)
        try:
            self.repo.add(row)
            self.db.flush()
            self.audit.record(
                row.__tablename__, row.id, "INSERT", None, serialize_row(row), user.id
            )
            self.db.commit()
            return row, {}
        except IntegrityError:
            self.db.rollback()
            return None, {"code": "このコードは既に使用されています。"}

    def update(self, user: User, row_id: int, form: dict[str, Any]) -> tuple[Any | None, dict[str, str]]:
        self.ensure_can_edit(user)
        row = self.repo.get(row_id)
        if row is None:
            return None, {"_global": "対象データが見つかりません。"}
        submitted_version = int(form.get("version", 0) or 0)
        if submitted_version != row.version:
            return row, {"_global": LOCK_ERROR}
        data = self.normalize(form)
        validation = self.validate(data, row_id=row.id)
        if not validation.ok:
            return row, validation.errors
        before = serialize_row(row)
        for key, value in data.items():
            setattr(row, key, value)
        row.updated_by = user.id
        row.version += 1
        try:
            self.db.flush()
            self.audit.record(row.__tablename__, row.id, "UPDATE", before, serialize_row(row), user.id)
            self.db.commit()
            return row, {}
        except IntegrityError:
            self.db.rollback()
            return row, {"code": "このコードは既に使用されています。"}

    def disable(self, user: User, row_id: int) -> Any | None:
        self.ensure_can_edit(user)
        row = self.repo.get(row_id)
        if row is None:
            return None
        before = serialize_row(row)
        row.is_active = False
        row.updated_by = user.id
        row.version += 1
        self.audit.record(row.__tablename__, row.id, "DISABLE", before, serialize_row(row), user.id)
        self.db.commit()
        return row

