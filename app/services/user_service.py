from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.services.audit_service import AuditService, serialize_row
from app.services.security import hash_password

ROLES = {"admin", "readonly"}
# password_hashは監査ログへ残さない。
AUDIT_COLUMNS = ["login_id", "display_name", "role", "is_active"]
DUPLICATE_ERROR = "このログインIDは既に使われています。"


class UserService:
    def __init__(self, db: Session):
        self.db = db
        self.repo = UserRepository(db)
        self.audit = AuditService(db)

    @staticmethod
    def ensure_admin(user: User) -> None:
        if user.role != "admin":
            raise PermissionError("権限がありません。")

    def create(
        self, actor: User, login_id: str, display_name: str, password: str, role: str
    ) -> tuple[User | None, dict[str, str]]:
        self.ensure_admin(actor)
        login_id, display_name = login_id.strip(), display_name.strip()
        errors = {}
        for name, value, max_length in (("login_id", login_id, 64), ("display_name", display_name, 255)):
            if not value:
                errors[name] = "必須項目です。"
            elif len(value) > max_length:
                errors[name] = f"{max_length}文字以内で入力してください。"
        if not password:
            errors["password"] = "必須項目です。"
        if role not in ROLES:
            errors["role"] = "権限を選んでください。"
        if "login_id" not in errors and self.repo.get_by_login_id(login_id):
            errors["login_id"] = DUPLICATE_ERROR
        if errors:
            return None, errors
        row = User(
            login_id=login_id, display_name=display_name,
            password_hash=hash_password(password), role=role, is_active=True,
        )
        try:
            self.repo.add(row)
            self.audit.record("user", row.id, "INSERT", None, serialize_row(row, AUDIT_COLUMNS), actor.id)
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            return None, {"login_id": DUPLICATE_ERROR}
        return row, {}

    def update(self, actor: User, row: User, display_name: str, role: str, is_active: bool) -> str | None:
        self.ensure_admin(actor)
        if row.id == actor.id and (role != row.role or not is_active):
            return "自分自身の権限の変更や無効化はできません。"
        if not display_name.strip() or role not in ROLES:
            return "表示名と権限を確認してください。"
        before = serialize_row(row, AUDIT_COLUMNS)
        row.display_name, row.role, row.is_active = display_name.strip(), role, is_active
        self._save(actor, row, "UPDATE", before)
        return None

    def set_active(self, actor: User, row: User, is_active: bool) -> str | None:
        self.ensure_admin(actor)
        if row.id == actor.id and not is_active:
            return "自分自身は無効にできません。"
        if row.is_active == is_active:
            return None
        before = serialize_row(row, AUDIT_COLUMNS)
        row.is_active = is_active
        self._save(actor, row, "RESTORE" if is_active else "DISABLE", before)
        return None

    def _save(self, actor: User, row: User, operation: str, before: dict) -> None:
        self.audit.record("user", row.id, operation, before, serialize_row(row, AUDIT_COLUMNS), actor.id)
        self.db.commit()
