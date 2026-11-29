"""適用期間を持つ版から、ある日に有効な版を選ぶ。frontend/src/formula.js の asOf と同じ仕様。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import UniqueConstraint


@dataclass(frozen=True)
class Revision:
    """1つの版。開始日と終了日は、どちらもその日を含む。終了日がなければ無期限。"""

    start: date
    end: date | None
    value: Any


def to_date(value: Any) -> date | None:
    """日付として扱える値。時刻は切り捨てる。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def as_of(revisions: list[Revision], day: date | None) -> Revision | None:
    """その日に有効な版。期間が重なるときは、開始日の新しい版を使う。"""
    if day is None:
        return None
    return max(
        (row for row in revisions if row.start <= day and (row.end is None or row.end >= day)),
        key=lambda row: row.start, default=None,
    )


def is_unique_together(table, names: set[str]) -> bool:
    """列の組み合わせに、主キーか一意制約があるか。"""
    if {column.name for column in table.primary_key.columns} == names:
        return True
    unique = [index for index in table.indexes if index.unique]
    unique += [item for item in table.constraints if isinstance(item, UniqueConstraint)]
    return any({column.name for column in item.columns} == names for item in unique)
