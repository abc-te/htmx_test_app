from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.audit_log import AuditLog
from app.models.data_permission import DataPermission
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.user import User


NON_EDITABLE_COLUMNS = {
    "id", "created_at", "created_by", "updated_at", "updated_by", "version", "is_active"
}


class DataPermissionService:
    def __init__(self, db: Session):
        self.db = db

    @staticmethod
    def ensure_admin(user: User) -> None:
        if user.role != "admin":
            raise PermissionError("権限設定を管理する権限がありません。")

    def get(self, user: User, table_id: int) -> DataPermission | None:
        if user.role == "admin":
            return None
        permission = self.db.scalar(
            select(DataPermission).where(
                DataPermission.user_id == user.id,
                DataPermission.table_id == table_id,
                DataPermission.can_view.is_(True),
            )
        )
        if permission is None:
            raise HTTPException(status_code=403, detail="このテーブルを閲覧する権限がありません。")
        return permission

    def list_allowed_table_ids(self, user: User) -> set[int] | None:
        if user.role == "admin":
            return None
        return set(
            self.db.scalars(
                select(DataPermission.table_id).where(
                    DataPermission.user_id == user.id,
                    DataPermission.can_view.is_(True),
                )
            ).all()
        )

    @staticmethod
    def can_edit(user: User, permission: DataPermission | None) -> bool:
        return user.role == "admin" or bool(permission and permission.can_edit)

    @staticmethod
    def visible_names(
        user: User, permission: DataPermission | None, all_names: list[str]
    ) -> set[str]:
        if user.role == "admin" or not permission or not permission.visible_columns:
            return set(all_names)
        return set(permission.visible_columns) & set(all_names)

    @staticmethod
    def editable_names(
        user: User, permission: DataPermission | None, all_names: list[str]
    ) -> set[str]:
        if user.role == "admin":
            return set(all_names) - (NON_EDITABLE_COLUMNS - {"is_active"})
        if not permission or not permission.can_edit:
            return set()
        return set(permission.editable_columns) & set(all_names) - NON_EDITABLE_COLUMNS

    def page_data(self, actor: User, selected_user_id: int | None = None) -> dict[str, Any]:
        self.ensure_admin(actor)
        users = self.db.scalars(select(User).order_by(User.display_name, User.id)).all()
        selected = self.db.get(User, selected_user_id) if selected_user_id else next(
            (item for item in users if item.role != "admin"), users[0] if users else None
        )
        tables = self.db.scalars(
            select(ManagedTable)
            .options(selectinload(ManagedTable.columns))
            .where(ManagedTable.is_active.is_(True))
            .order_by(ManagedTable.logical_table_name)
        ).all()
        permission_by_table = {}
        if selected:
            permission_by_table = {
                item.table_id: item
                for item in self.db.scalars(
                    select(DataPermission).where(DataPermission.user_id == selected.id)
                ).all()
            }
        entries = []
        for table in tables:
            columns = sorted(
                (column for column in table.columns if column.is_active),
                key=lambda column: (column.sort_order is None, column.sort_order or 0, column.id),
            )
            permission = permission_by_table.get(table.id)
            all_names = [column.physical_column_name for column in columns]
            visible = set(
                all_names
                if permission and permission.can_view and not permission.visible_columns
                else (permission.visible_columns if permission and permission.can_view else [])
            )
            editable = set(permission.editable_columns if permission else [])
            entries.append(
                {
                    "table": table,
                    "columns": columns,
                    "permission": permission,
                    "visible": visible,
                    "editable": editable,
                }
            )
        return {"users": users, "selected_user": selected, "entries": entries}

    def save(
        self,
        actor: User,
        user_id: int,
        table_id: int,
        can_view: bool,
        can_edit: bool,
        visible_columns: list[str],
        editable_columns: list[str],
    ) -> None:
        self.ensure_admin(actor)
        target = self.db.get(User, user_id)
        table = self.db.scalar(
            select(ManagedTable)
            .options(selectinload(ManagedTable.columns))
            .where(ManagedTable.id == table_id)
        )
        if target is None or table is None:
            raise HTTPException(status_code=404, detail="ユーザーまたはテーブルが見つかりません。")
        if target.role == "admin":
            raise HTTPException(status_code=409, detail="管理者は常に全権限を持ちます。")
        names = {column.physical_column_name for column in table.columns if column.is_active}
        required_visible = {
            column.physical_column_name
            for column in table.columns
            if column.is_active and column.is_primary_key
        }
        visible = sorted((set(visible_columns) & names) | (required_visible if can_view else set()))
        editable = sorted(set(editable_columns) & set(visible) - NON_EDITABLE_COLUMNS)
        can_edit = bool(can_view and can_edit)
        if not can_view:
            visible, editable = [], []
        permission = self.db.scalar(
            select(DataPermission).where(
                DataPermission.user_id == user_id, DataPermission.table_id == table_id
            )
        )
        before = self._snapshot(permission)
        if permission is None:
            permission = DataPermission(user_id=user_id, table_id=table_id)
            self.db.add(permission)
            self.db.flush()
        permission.can_view = can_view
        permission.can_edit = can_edit
        permission.visible_columns = visible
        permission.editable_columns = editable
        after = self._snapshot(permission)
        self.db.add(
            AuditLog(
                entity_type="data_permission",
                entity_id=permission.id,
                operation="UPDATE" if before else "INSERT",
                before_data=before,
                after_data=after,
                changed_by=actor.id,
            )
        )
        self.db.commit()

    @staticmethod
    def _snapshot(permission: DataPermission | None) -> dict[str, Any] | None:
        if permission is None:
            return None
        return {
            "user_id": permission.user_id,
            "table_id": permission.table_id,
            "can_view": permission.can_view,
            "can_edit": permission.can_edit,
            "visible_columns": permission.visible_columns,
            "editable_columns": permission.editable_columns,
        }
