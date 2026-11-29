"""適用が始まった版の変更を拒否する。管理者は、理由を残して訂正できる。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import DateTime, Integer, Numeric, func, or_, select
from sqlalchemy.orm import selectinload

from app.config import settings
from app.models.audit_log import AuditLog
from app.models.input_rule import InputRule
from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.managed_table_period import ManagedTablePeriod, ManagedTablePeriodProtection, PeriodCorrection
from app.models.user import User
from app.services.data_editor_constants import SYSTEM_WRITE_COLUMNS
from app.services.formula_engine import FormulaError, asof_specs
from app.services.period_versions import to_date

MAX_REASON_LENGTH = 500
REFUSED = (
    "適用が始まっている版は変更できません。値を変えるときは、新しい適用開始日の行を足してください。"
    "誤りを直すときは、管理者に依頼してください。"
)


def business_today() -> date:
    """業務の日付。サーバーの時刻帯によらない。"""
    return datetime.now(timezone(timedelta(hours=settings.utc_offset_hours))).date()


@dataclass
class Correction:
    """過去の日に影響する変更。daysは行ごとの、影響する最初の日（影響しなければNone）。"""

    days: list[date | None]
    today: date
    reason: str = ""
    counts: list[dict[str, Any]] = field(default_factory=list)

    @property
    def first(self) -> date:
        return min(day for day in self.days if day is not None)

    def detail(self) -> dict[str, Any]:
        return {"from": self.first.isoformat(), "rows": self.counts}


def first_affected_day(before, after, setting: ManagedTablePeriod, values: set[str]) -> date | None:
    """変更によって、有効な値が変わりうる最初の日。"""
    def span(row):
        start = to_date(row.get(setting.from_column)) if row else None
        end = to_date(row.get(setting.to_column)) if row and setting.to_column else None
        return None if start is None or (end is not None and end < start) else (start, end)

    old, new = span(before), span(after)
    if old is None or new is None:
        return (old or new or (None,))[0]
    if any(before.get(name) != after.get(name) for name in values | set(setting.key_columns)):
        return min(old[0], new[0])
    days = []
    if old[0] != new[0]:
        days.append(min(old[0], new[0]))
    if old[1] != new[1]:
        # 短いほうの終了日の翌日から、有効な値が変わる。
        days.append(min(end for end in (old[1], new[1]) if end is not None) + timedelta(days=1))
    return min(days, default=None)


class DataEditorProtectionMixin:
    def period_protected(self, managed: ManagedTable) -> bool:
        return (
            self.db.get(ManagedTablePeriodProtection, managed.id) is not None
            and self.db.get(ManagedTablePeriod, managed.id) is not None
        )

    def check_periods(self, managed: ManagedTable, table, pk_names: list[str], changes, user: User, reason: str = "") -> Correction | None:
        """過去の日に影響する変更。なければNone。保存してよいかは、呼び出し側で決める。"""
        if not self.period_protected(managed):
            return None
        setting = self.db.get(ManagedTablePeriod, managed.id)
        users = self._period_users(managed)
        # 備考などの文字の列は、値として参照されていなければ直せる。
        values = {
            name for name in table.c.keys()
            if isinstance(table.c[name].type, (Integer, Numeric)) and name not in SYSTEM_WRITE_COLUMNS | set(pk_names)
        } | {spec.result_column for _, spec in users}
        today = business_today()
        days = [first_affected_day(before, after, setting, values) for before, after in changes]
        days = [day if day is not None and day < today else None for day in days]
        if not any(days):
            return None
        correction = Correction(days, today, reason.strip())
        if user.role == "admin":
            past = [change for change, day in zip(changes, days, strict=True) if day is not None]
            correction.counts = self._past_rows(managed, table, users, past, correction)
        return correction

    def enforce_periods(self, managed: ManagedTable, table, pk_names: list[str], changes, user: User, reason: str = "") -> Correction | None:
        correction = self.check_periods(managed, table, pk_names, changes, user, reason)
        if correction is None:
            return None
        error = self.correction_error(correction, user)
        if error is not None:
            self.db.rollback()
            raise HTTPException(status_code=422, detail=error)
        return correction

    def correction_error(self, correction: Correction, user: User) -> dict[str, Any] | None:
        if user.role != "admin":
            return {"message": REFUSED}
        if not correction.reason:
            return {"message": "過去の日に影響する変更です。訂正の理由を入力してください。", "correction": correction.detail()}
        if len(correction.reason) > MAX_REASON_LENGTH:
            return {"message": f"訂正の理由は{MAX_REASON_LENGTH}文字以内で入力してください。", "correction": correction.detail()}
        return None

    def record_corrections(self, correction: Correction | None, logs: list[AuditLog]) -> None:
        """理由を変更履歴に結び付けて残す。"""
        if correction is None:
            return
        self.db.flush()
        self.db.add_all(
            PeriodCorrection(audit_log_id=log.id, affected_from=day, reason=correction.reason)
            for log, day in zip(logs, correction.days, strict=True)
            if day is not None
        )

    def _period_users(self, managed: ManagedTable):
        """この表の版を参照する、（式を持つ表, 参照の内容）。"""
        formulas = [
            (owner, rule.expression)
            for rule, owner in self.db.execute(
                select(InputRule, ManagedTable)
                .join(ManagedTable, ManagedTable.id == InputRule.table_id)
                .where(InputRule.status == "active", InputRule.expression.contains("LOOKUPASOF"))
            )
        ] + [
            (column.table, column.calculation_formula)
            for column in self.db.scalars(
                select(ManagedColumn)
                .options(selectinload(ManagedColumn.table))
                .where(ManagedColumn.is_active.is_(True), ManagedColumn.calculation_formula.contains("LOOKUPASOF"))
            )
        ]
        found = []
        for owner, formula in formulas:
            try:
                specs = asof_specs(formula)
            except FormulaError:
                continue
            found += [(owner, spec) for spec in specs if owner.is_active and self._targets(spec.table_name, owner, managed)]
        return found

    def _past_rows(self, managed: ManagedTable, table, users, changes, correction: Correction) -> list[dict[str, Any]]:
        """参照する値が変わりうる、過去の行の件数。"""
        groups: dict[int, tuple[ManagedTable, list]] = {}
        for owner, spec in users:
            try:
                owner_table = self._physical_table(owner)
            except HTTPException:
                continue
            if not {spec.basis, *spec.references} <= set(owner_table.c.keys()):
                continue
            clause = self._version_clause(owner_table, table, managed, spec, changes, False)
            if clause is None:
                continue
            basis = owner_table.c[spec.basis]
            first, today = correction.first, correction.today
            if isinstance(basis.type, DateTime):
                first, today = (datetime(day.year, day.month, day.day) for day in (first, today))
            groups.setdefault(owner.id, (owner, []))[1].append(clause[0] & (basis >= first) & (basis < today))
        result = []
        for owner, clauses in groups.values():
            owner_table = self._physical_table(owner)
            count = self.db.scalar(select(func.count()).select_from(owner_table).where(or_(*clauses)))
            if count:
                result.append({"table": owner.logical_table_name, "count": count})
        return result
