from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.user import User
from app.services.audit_service import AuditService, serialize_row

LOCK_ERROR = "他のユーザーによって更新されています。画面を再読み込みしてから再度編集してください。"


class ConflictError(Exception):
    """画面を開いた後に、他の利用者が更新した。"""


@dataclass(frozen=True)
class FieldSpec:
    name: str
    label: str
    type: str = "text"
    required: bool = False
    max_length: int | None = None
    choices: tuple[tuple[str, str], ...] = ()


class MetadataPermissionMixin:
    def ensure_can_view(self, user: User) -> None:
        if user.role not in {"admin", "readonly"}:
            raise PermissionError("権限がありません。")

    def ensure_can_edit(self, user: User) -> None:
        if user.role != "admin":
            raise PermissionError("権限がありません。")

    def ensure_can_import(self, user: User) -> None:
        self.ensure_can_edit(user)


def parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).lower() in {"on", "true", "1", "yes", "有効", "必須", "はい"}


def normalize_form(form: dict[str, Any], fields: list[FieldSpec]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for field in fields:
        raw = form.get(field.name)
        if field.type == "checkbox":
            data[field.name] = parse_bool(raw)
        elif field.type == "number":
            data[field.name] = int(raw) if raw not in (None, "") else None
        else:
            data[field.name] = str(raw).strip() if raw not in (None, "") else None
    return data


def validate_required_and_lengths(data: dict[str, Any], fields: list[FieldSpec]) -> dict[str, str]:
    errors: dict[str, str] = {}
    for field in fields:
        value = data.get(field.name)
        if field.required and (value is None or value == ""):
            errors[field.name] = "必須項目です。"
        if field.max_length and value and len(str(value)) > field.max_length:
            errors[field.name] = f"{field.max_length}文字以内で入力してください。"
    return errors


def commit_with_integrity(db: Session, errors: dict[str, str]) -> dict[str, str]:
    try:
        db.commit()
        return {}
    except IntegrityError:
        db.rollback()
        return errors
