from typing import Any

from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.repositories.audit_log_repository import AuditLogRepository


def serialize_row(row: Any, columns: list[str] | None = None) -> dict:
    names = columns or [column.name for column in row.__table__.columns]
    data = {}
    for name in names:
        value = getattr(row, name)
        data[name] = value.isoformat() if hasattr(value, "isoformat") else value
    return data


class AuditService:
    def __init__(self, db: Session):
        self.repo = AuditLogRepository(db)

    def record(
        self,
        entity_type: str,
        entity_id: int,
        operation: str,
        before_data: dict | None,
        after_data: dict | None,
        changed_by: int,
        request_id: str | None = None,
    ) -> AuditLog:
        return self.repo.add(
            AuditLog(
                entity_type=entity_type,
                entity_id=entity_id,
                operation=operation,
                before_data=before_data,
                after_data=after_data,
                changed_by=changed_by,
                request_id=request_id,
            )
        )
