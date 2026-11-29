from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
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


@dataclass(frozen=True)
class PermissionState:
    """1テーブル分の権限。levelに応じて無意味な列の指定を除いて持つ。"""

    level: str
    visible: frozenset[str]
    editable: frozenset[str]

    @classmethod
    def build(cls, level: str, visible: Iterable[str], editable: Iterable[str]) -> PermissionState:
        return cls(
            level,
            frozenset() if level == "none" else frozenset(visible),
            frozenset(editable) if level == "edit" else frozenset(),
        )

    def with_required(self, required: set[str]) -> PermissionState:
        return self if self.level == "none" else PermissionState(
            self.level, self.visible | required, self.editable
        )

    @property
    def token(self) -> str:
        source = json.dumps([self.level, sorted(self.visible), sorted(self.editable)])
        return hashlib.sha256(source.encode()).hexdigest()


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

    def readable_names(self, user: User, table: ManagedTable) -> set[str] | None:
        """参照先として値を見られる列。Noneは制限なし（管理者）。権限がなければ空。"""
        if user.role == "admin":
            return None
        permission = self.db.scalar(
            select(DataPermission).where(
                DataPermission.user_id == user.id,
                DataPermission.table_id == table.id,
                DataPermission.can_view.is_(True),
            )
        )
        if permission is None:
            return set()
        names = [column.physical_column_name for column in table.columns if column.is_active]
        return self.visible_names(user, permission, names)

    def accessible_names(self, user: User) -> dict[str, list[str]]:
        """制限ユーザーが編集できる表と、見るだけの表の名前。"""
        names: dict[str, list[str]] = {"editable": [], "viewable": []}
        if user.role == "admin":
            return names
        rows = self.db.execute(
            select(ManagedTable.logical_table_name, DataPermission.can_edit)
            .join(ManagedTable, ManagedTable.id == DataPermission.table_id)
            .where(
                DataPermission.user_id == user.id,
                DataPermission.can_view.is_(True),
                ManagedTable.is_active.is_(True),
            )
            .order_by(ManagedTable.logical_table_name, ManagedTable.id)
        )
        for name, can_edit in rows:
            names["editable" if can_edit else "viewable"].append(name)
        return names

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
            return set(all_names) - NON_EDITABLE_COLUMNS
        if not permission or not permission.can_edit:
            return set()
        return set(permission.editable_columns) & set(all_names) - NON_EDITABLE_COLUMNS

    @staticmethod
    def _active_columns(table: ManagedTable) -> list[ManagedColumn]:
        return sorted(
            (column for column in table.columns if column.is_active),
            key=lambda column: (column.sort_order is None, column.sort_order or 0, column.id),
        )

    @staticmethod
    def _required_names(columns: list[ManagedColumn]) -> set[str]:
        return {column.physical_column_name for column in columns if column.is_primary_key}

    @staticmethod
    def _editable_candidates(columns: list[ManagedColumn]) -> set[str]:
        return {
            column.physical_column_name
            for column in columns
            if column.column_kind != "calculated" and not column.is_primary_key
        } - NON_EDITABLE_COLUMNS

    def _current_state(
        self, permission: DataPermission | None, columns: list[ManagedColumn]
    ) -> PermissionState:
        if permission is None or not permission.can_view:
            return PermissionState.build("none", [], [])
        names = {column.physical_column_name for column in columns}
        return PermissionState.build(
            "edit" if permission.can_edit else "view",
            # 空のvisible_columnsは「すべての列」を表す。
            names & set(permission.visible_columns) if permission.visible_columns else names,
            set(permission.editable_columns) & self._editable_candidates(columns),
        ).with_required(self._required_names(columns))

    def _tables(self) -> list[ManagedTable]:
        return list(
            self.db.scalars(
                select(ManagedTable)
                .options(selectinload(ManagedTable.columns))
                .where(ManagedTable.is_active.is_(True))
                .order_by(ManagedTable.logical_table_name, ManagedTable.id)
            )
        )

    def _permissions(self, user_id: int) -> dict[int, DataPermission]:
        return {
            item.table_id: item
            for item in self.db.scalars(select(DataPermission).where(DataPermission.user_id == user_id))
        }

    def page_data(
        self,
        actor: User,
        selected_user_id: int | None = None,
        submitted: dict[int, tuple[PermissionState, str]] | None = None,
        errors: dict[int, str] | None = None,
    ) -> dict[str, Any]:
        self.ensure_admin(actor)
        users = self.db.scalars(select(User).order_by(User.display_name, User.id)).all()
        selected = self.db.get(User, selected_user_id) if selected_user_id else next(
            (item for item in users if item.role != "admin"), users[0] if users else None
        )
        permissions = self._permissions(selected.id) if selected else {}
        entries = []
        for table in self._tables():
            columns = self._active_columns(table)
            required = self._required_names(columns)
            state = self._current_state(permissions.get(table.id), columns)
            token = state.token
            if submitted and table.id in submitted:
                # 保存できなかったときは、入力内容と、開いた時点の状態を保つ。
                state, token = submitted[table.id]
                state = state.with_required(required)
            entries.append(
                {
                    "table": table,
                    "columns": columns,
                    "level": state.level,
                    "visible": state.visible,
                    "editable": state.editable,
                    "required": required,
                    "editable_names": self._editable_candidates(columns),
                    "token": token,
                    "changed": state.token != token,
                    "error": (errors or {}).get(table.id),
                }
            )
        return {"users": users, "selected_user": selected, "entries": entries}

    def save_all(
        self, actor: User, user_id: int, submitted: dict[int, tuple[PermissionState, str]]
    ) -> tuple[int, dict[int, str]]:
        """変更のあったテーブルだけを、まとめて保存する。1件でもエラーがあれば何も保存しない。"""
        self.ensure_admin(actor)
        target = self.db.get(User, user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="ユーザーが見つかりません。")
        if target.role == "admin":
            raise HTTPException(status_code=409, detail="管理者は常に全権限を持ちます。")
        # 同じ人の権限を複数の管理者が同時に保存しても、上書きしないよう直列にする。
        self.db.execute(select(User.id).where(User.id == user_id).with_for_update())
        permissions = self._permissions(user_id)
        errors: dict[int, str] = {}
        changes = []
        for table in self._tables():
            if table.id not in submitted:
                continue
            columns = self._active_columns(table)
            names = {column.physical_column_name for column in columns}
            state, original = submitted[table.id]
            state = PermissionState.build(
                state.level, state.visible & names, state.editable & self._editable_candidates(columns)
            ).with_required(self._required_names(columns))
            if state.token == original:
                continue
            permission = permissions.get(table.id)
            current = self._current_state(permission, columns)
            if state == current:
                continue
            if current.token != original:
                errors[table.id] = "他の管理者が変更しました。画面を開き直して、最新の設定を確認してください。"
            elif state.level not in {"none", "view", "edit"}:
                errors[table.id] = "権限を選んでください。"
            elif state.level != "none" and not state.visible:
                errors[table.id] = "見せる列を1つ以上選んでください。"
            elif state.level == "edit" and not state.editable:
                errors[table.id] = "編集できる列を1つ以上選ぶか、「閲覧のみ」にしてください。"
            elif not state.editable <= state.visible:
                errors[table.id] = "編集できる列は、見せる列の中から選んでください。"
            else:
                changes.append((table, permission, state, names))
        if errors:
            self.db.rollback()
            return 0, errors
        for table, permission, state, names in changes:
            before = self._snapshot(permission)
            show_all = permission is not None and permission.can_view and not permission.visible_columns
            if permission is None:
                permission = DataPermission(user_id=user_id, table_id=table.id)
                self.db.add(permission)
            permission.can_view = state.level != "none"
            permission.can_edit = state.level == "edit"
            # 「すべての列」の設定は、全列を選んでいる間は保つ。
            keep_all = show_all and permission.can_view and state.visible == names
            permission.visible_columns = [] if keep_all else sorted(state.visible)
            permission.editable_columns = sorted(state.editable)
            self.db.flush()
            self.db.add(
                AuditLog(
                    entity_type="data_permission",
                    entity_id=permission.id,
                    operation="UPDATE" if before else "INSERT",
                    before_data=before,
                    after_data=self._snapshot(permission),
                    changed_by=actor.id,
                )
            )
        self.db.commit()
        return len(changes), {}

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
