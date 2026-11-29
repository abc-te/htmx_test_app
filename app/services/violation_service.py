from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models.input_rule import InputRule
from app.models.input_rule_violation import InputRuleCheck, InputRuleViolation
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.user import User
from app.services.data_permission_service import DataPermissionService

PAGE_SIZE = 50
CAUSE_LABELS = {
    "activation": "ルールを有効にしたとき",
    "reference_change": "他の行や表の変更",
    "recheck": "再検査",
}


def needs_recheck(check: InputRuleCheck | None) -> bool:
    if check is None or check.checked_at is None:
        return True
    return check.marked_at is not None and check.marked_at >= check.checked_at


class ViolationService:
    def __init__(self, db: Session):
        self.db = db
        self.permissions = DataPermissionService(db)

    def visible_rules(self, user: User) -> list[tuple[InputRule, ManagedTable, ManagedColumn]]:
        """利用者が違反を見られる、有効なルール（対象列を閲覧できるもの）。"""
        rows = self.db.execute(
            select(InputRule, ManagedTable, ManagedColumn)
            .join(ManagedTable, ManagedTable.id == InputRule.table_id)
            .join(ManagedColumn, ManagedColumn.id == InputRule.target_column_id)
            .options(selectinload(ManagedTable.columns))
            .where(InputRule.status == "active", ManagedTable.is_active.is_(True))
            .order_by(ManagedTable.logical_table_name, InputRule.id)
        ).all()
        readable: dict[int, set[str] | None] = {}
        result = []
        for rule, table, column in rows:
            if table.id not in readable:
                readable[table.id] = self.permissions.readable_names(user, table)
            names = readable[table.id]
            if names is None or column.physical_column_name in names:
                result.append((rule, table, column))
        return result

    def page(
        self, user: User, table_id: int | None, rule_id: int | None, state: str, page: int
    ) -> dict[str, Any]:
        rules = self.visible_rules(user)
        by_rule = {rule.id: (rule, table, column) for rule, table, column in rules}
        tables = {table.id: table for _, table, _ in rules}
        selected = [
            rule.id for rule, table, _ in rules
            if (table_id is None or table.id == table_id) and (rule_id is None or rule.id == rule_id)
        ]
        resolved = state == "resolved"
        conditions = [
            InputRuleViolation.rule_id.in_(selected),
            InputRuleViolation.resolved_at.is_not(None) if resolved else InputRuleViolation.resolved_at.is_(None),
        ]
        total = self.db.scalar(select(func.count()).select_from(InputRuleViolation).where(*conditions)) or 0
        pages = max(1, -(-total // PAGE_SIZE))
        page = min(max(page, 1), pages)
        order = InputRuleViolation.resolved_at if resolved else InputRuleViolation.detected_at
        rows = self.db.scalars(
            select(InputRuleViolation)
            .where(*conditions)
            .order_by(order.desc(), InputRuleViolation.id.desc())
            .offset((page - 1) * PAGE_SIZE)
            .limit(PAGE_SIZE)
        ).all()
        open_counts = dict(
            self.db.execute(
                select(InputRuleViolation.rule_id, func.count())
                .where(InputRuleViolation.rule_id.in_(by_rule), InputRuleViolation.resolved_at.is_(None))
                .group_by(InputRuleViolation.rule_id)
            ).all()
        )
        checks = {
            check.rule_id: check
            for check in self.db.scalars(select(InputRuleCheck).where(InputRuleCheck.rule_id.in_(by_rule)))
        }
        return {
            "items": [self._item(row, *by_rule[row.rule_id], user) for row in rows],
            "rules": [
                {
                    "rule": rule, "table": table, "column": column, "count": open_counts.get(rule.id, 0),
                    "check": checks.get(rule.id), "needs_recheck": needs_recheck(checks.get(rule.id)),
                }
                for rule, table, column in rules
            ],
            "tables": sorted(tables.values(), key=lambda table: table.logical_table_name),
            "open_total": sum(open_counts.values()),
            "total": total,
            "page": page,
            "pages": pages,
            "table_id": table_id,
            "rule_id": rule_id,
            "state": "resolved" if resolved else "open",
        }

    def _item(self, row, rule, table, column, user) -> dict[str, Any]:
        labels = {item.physical_column_name: item.logical_column_name for item in table.columns}
        query = urlencode({"table": table.id, "row": json.dumps(row.row_key, ensure_ascii=False)})
        return {
            "violation": row,
            "rule": rule,
            "table": table,
            "column": column,
            "key": "、".join(f"{labels.get(name, name)}: {value}" for name, value in row.row_key.items()),
            "cause": CAUSE_LABELS.get(row.cause, row.cause),
            # 計算結果は、見られない列や表の値を含みうるため、管理者だけに示す。
            "result": row.result if user.role == "admin" else None,
            "link": f"/data-editor?{query}",
        }

    def open_count(self, user: User, table_id: int) -> int:
        rule_ids = [rule.id for rule, table, _ in self.visible_rules(user) if table.id == table_id]
        if not rule_ids:
            return 0
        return self.db.scalar(
            select(func.count()).select_from(InputRuleViolation).where(
                InputRuleViolation.rule_id.in_(rule_ids), InputRuleViolation.resolved_at.is_(None)
            )
        ) or 0
