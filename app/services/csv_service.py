import csv
import io
from typing import Any

from sqlalchemy.orm import Session

from app.master_configs.base import MasterConfig
from app.models.user import User
from app.services.audit_service import serialize_row
from app.services.master_service import MasterService


class CsvService:
    def __init__(self, db: Session, config: MasterConfig):
        self.db = db
        self.config = config
        self.master = MasterService(db, config)

    def export(self, user: User, keyword: str | None, active: str) -> str:
        rows, _ = self.master.list_rows(user, keyword, active)
        output = io.StringIO()
        writer = csv.writer(output)
        headers = [column.name for column in self.config.columns]
        writer.writerow(headers)
        for row in rows:
            writer.writerow([getattr(row, name) for name in headers])
        return "\ufeff" + output.getvalue()

    def import_csv(self, user: User, content: bytes) -> tuple[int, list[dict[str, Any]]]:
        self.master.ensure_can_import(user)
        text = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        allowed = {column.name for column in self.config.editable_columns}
        errors = []
        pending: list[dict[str, Any]] = []
        for index, row in enumerate(reader, start=2):
            data = {key: value for key, value in row.items() if key in allowed}
            if "is_active" in data:
                data["is_active"] = str(data["is_active"]).lower() in {"true", "1", "yes", "on", "有効"}
            normalized = self.master.normalize(data)
            existing = self.master.repo.get_by_code(normalized.get("code") or "")
            validation = self.master.validate(normalized, row_id=existing.id if existing else None)
            if not validation.ok:
                errors.append({"line": index, "errors": validation.errors})
            pending.append(data)
        if errors:
            return 0, errors
        count = 0
        for data in pending:
            normalized = self.master.normalize(data)
            existing = self.master.repo.get_by_code(normalized["code"])
            if existing:
                before = serialize_row(existing)
                for key, value in normalized.items():
                    setattr(existing, key, value)
                existing.updated_by = user.id
                existing.version += 1
                self.master.audit.record(
                    existing.__tablename__, existing.id, "CSV_IMPORT", before, serialize_row(existing), user.id
                )
            else:
                row = self.config.model(**normalized, created_by=user.id, updated_by=user.id, version=1)
                self.master.repo.add(row)
                self.db.flush()
                self.master.audit.record(
                    row.__tablename__, row.id, "CSV_IMPORT", None, serialize_row(row), user.id
                )
            count += 1
        self.db.commit()
        return count, []
