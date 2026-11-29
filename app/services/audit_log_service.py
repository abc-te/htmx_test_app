from __future__ import annotations

from datetime import date, datetime, time
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.managed_table_period import PeriodCorrection
from app.models.user import User
from app.services.column_metadata_service import COLUMN_FIELDS
from app.services.input_rule_service import RULE_FIELDS
from app.services.representative_value_service import VALUE_FIELDS
from app.services.table_metadata_service import TABLE_FIELDS
from app.services.table_period_service import PERIOD_FIELDS
from app.services.trend_service import TREND_FIELDS


SENSITIVE_WORDS = {"password", "secret", "token", "hash"}
OPERATION_LABELS = {
    "INSERT": "登録",
    "UPDATE": "更新",
    "DISABLE": "無効化",
    "IMPORT": "CSV取込",
    "DELETE": "削除",
    "RESTORE": "復元",
    "REVERT": "取消",
}


COMMON_LABELS = {
    "is_active": "有効", "version": "版", "updated_at": "更新日時", "updated_by": "更新した人のID",
    "created_at": "登録日時", "created_by": "登録した人のID", "table_id": "テーブルのID", "status": "状態",
}
METADATA_LABELS = {
    entity_type: COMMON_LABELS | {field.name: field.label for field in fields}
    for entity_type, fields in (
        ("managed_table", TABLE_FIELDS), ("managed_column", COLUMN_FIELDS),
        ("representative_value", VALUE_FIELDS), ("input_rule", RULE_FIELDS),
        ("trend_view", TREND_FIELDS), ("table_period", PERIOD_FIELDS),
    )
} | {
    "user": COMMON_LABELS | {"login_id": "ログインID", "display_name": "表示名", "role": "権限"},
    "change_proposal": COMMON_LABELS | {
        "title": "タイトル", "description": "説明", "proposal_data": "変更内容", "applied_revision": "DBへの反映",
    },
    "data_permission": COMMON_LABELS | {
        "user_id": "対象ユーザーのID", "can_view": "閲覧", "can_edit": "編集",
        "visible_columns": "見せる列", "editable_columns": "編集できる列",
    },
}


class AuditLogService:
    def __init__(self, db: Session):
        self.db = db

    @staticmethod
    def ensure_can_view(user: User) -> None:
        if user.role != "admin":
            raise PermissionError("変更履歴を閲覧する権限がありません。")

    @staticmethod
    def _safe_value(name: str, value: Any) -> Any:
        normalized = name.lower()
        if any(word in normalized for word in SENSITIVE_WORDS):
            return "••••••••"
        return value

    def _catalogue(self):
        tables = self.db.scalars(select(ManagedTable)).all()
        columns = self.db.scalars(select(ManagedColumn)).all()
        table_by_id = {table.id: table for table in tables}
        table_by_physical = {
            f"{table.schema_name}.{table.physical_table_name}": table for table in tables
        }
        column_labels = {
            table.id: {
                column.physical_column_name: column.logical_column_name
                for column in columns
                if column.table_id == table.id
            }
            for table in tables
        }
        return tables, table_by_id, table_by_physical, column_labels

    def bootstrap(self, user: User) -> dict[str, Any]:
        self.ensure_can_view(user)
        tables = self.db.scalars(
            select(ManagedTable).where(ManagedTable.is_active.is_(True)).order_by(
                ManagedTable.logical_table_name
            )
        ).all()
        users = self.db.scalars(select(User).order_by(User.display_name)).all()
        return {
            "users": [
                {"id": item.id, "login_id": item.login_id, "display_name": item.display_name}
                for item in users
            ],
            "tables": [
                {
                    "id": table.id,
                    "value": f"data:{table.schema_name}.{table.physical_table_name}",
                    "label": table.logical_table_name,
                }
                for table in tables
            ],
            "operations": [
                {"value": value, "label": label} for value, label in OPERATION_LABELS.items()
            ],
        }

    def list(
        self,
        user: User,
        page: int = 1,
        page_size: int = 50,
        scope: str = "all",
        entity_type: str | None = None,
        changed_by: int | None = None,
        operation: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        keyword: str | None = None,
    ) -> dict[str, Any]:
        self.ensure_can_view(user)
        page = max(page, 1)
        page_size = min(max(page_size, 1), 200)
        conditions = []
        if scope == "data":
            conditions.append(AuditLog.entity_type.like("data:%"))
        elif scope == "metadata":
            conditions.append(~AuditLog.entity_type.like("data:%"))
        if entity_type:
            conditions.append(AuditLog.entity_type == entity_type)
        if changed_by:
            conditions.append(AuditLog.changed_by == changed_by)
        if operation:
            conditions.append(AuditLog.operation == operation)
        if date_from:
            conditions.append(AuditLog.changed_at >= datetime.combine(date_from, time.min))
        if date_to:
            conditions.append(AuditLog.changed_at <= datetime.combine(date_to, time.max))
        keyword = (keyword or "").strip()
        if keyword:
            like = f"%{keyword}%"
            conditions.append(
                or_(
                    AuditLog.entity_type.ilike(like),
                    AuditLog.operation.ilike(like),
                    User.login_id.ilike(like),
                    User.display_name.ilike(like),
                )
            )

        base = select(AuditLog, User).outerjoin(User, User.id == AuditLog.changed_by)
        count_stmt = select(func.count()).select_from(AuditLog).outerjoin(
            User, User.id == AuditLog.changed_by
        )
        if conditions:
            base = base.where(*conditions)
            count_stmt = count_stmt.where(*conditions)
        total = self.db.scalar(count_stmt) or 0
        result = self.db.execute(
            base.order_by(AuditLog.changed_at.desc(), AuditLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()

        _, table_by_id, table_by_physical, column_labels = self._catalogue()
        items = [
            self._payload(log, changed_user, table_by_id, table_by_physical, column_labels)
            for log, changed_user in result
        ]
        corrections = {
            row.audit_log_id: {"reason": row.reason, "from": row.affected_from.isoformat()}
            for row in self.db.scalars(
                select(PeriodCorrection).where(PeriodCorrection.audit_log_id.in_([item["id"] for item in items]))
            )
        }
        for item in items:
            item["correction"] = corrections.get(item["id"])
        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total": total,
        }

    def _payload(self, log, changed_user, table_by_id, table_by_physical, column_labels):
        before = log.before_data or {}
        after = log.after_data or {}
        table = None
        entity_label = log.entity_type
        if log.entity_type.startswith("data:"):
            physical = log.entity_type.removeprefix("data:")
            table = table_by_physical.get(physical)
            entity_label = table.logical_table_name if table else physical
        elif log.entity_type == "managed_table":
            table = table_by_id.get(log.entity_id)
            entity_label = "テーブル定義"
        elif log.entity_type == "managed_column":
            table = table_by_id.get(after.get("table_id") or before.get("table_id"))
            entity_label = "列定義"
        elif log.entity_type == "change_proposal":
            table = table_by_id.get(after.get("table_id") or before.get("table_id"))
            entity_label = "変更案"
        elif log.entity_type == "input_rule":
            table = table_by_id.get(after.get("table_id") or before.get("table_id"))
            entity_label = "入力ルール"
        elif log.entity_type == "trend_view":
            table = table_by_id.get(after.get("table_id") or before.get("table_id"))
            entity_label = "推移"
        elif log.entity_type == "table_period":
            table = table_by_id.get(after.get("table_id") or before.get("table_id"))
            entity_label = "適用期間"
        elif log.entity_type == "representative_value":
            entity_label = "値の候補"
        elif log.entity_type == "user":
            entity_label = "ユーザー"
        elif log.entity_type == "data_permission":
            table = table_by_id.get(after.get("table_id") or before.get("table_id"))
            entity_label = "実データ権限"

        if log.entity_type.startswith("data:"):
            labels = column_labels.get(table.id, {}) if table else {}
        else:
            labels = METADATA_LABELS.get(log.entity_type, {})
        changes = []
        for name in sorted(set(before) | set(after)):
            if before.get(name) == after.get(name):
                continue
            old_value = self._safe_value(name, before.get(name))
            new_value = self._safe_value(name, after.get(name))
            changes.append(
                {
                    "field": name,
                    "label": labels.get(name, name),
                    "before": old_value,
                    "after": new_value,
                }
            )
        row_label = after.get("code") or before.get("code") or after.get("name") or before.get("name")
        return {
            "id": log.id,
            "changed_at": log.changed_at.isoformat(),
            "operation": log.operation,
            "operation_label": OPERATION_LABELS.get(log.operation, log.operation),
            "entity_type": log.entity_type,
            "entity_label": entity_label,
            "table_id": table.id if table else None,
            "table_label": table.logical_table_name if table else None,
            "entity_id": log.entity_id,
            "row_label": row_label,
            "user": {
                "id": log.changed_by,
                "login_id": changed_user.login_id if changed_user else None,
                "display_name": changed_user.display_name if changed_user else "不明なユーザー",
            },
            "changes": changes,
            "can_revert": (
                log.entity_type.startswith("data:")
                and log.operation in {"UPDATE", "IMPORT"}
                and bool(log.before_data)
            ),
        }
