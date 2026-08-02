from typing import Any

from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

from app.master_configs.base import MasterConfig


class MasterRepository:
    def __init__(self, db: Session, config: MasterConfig):
        self.db = db
        self.config = config

    def get(self, row_id: int) -> Any | None:
        return self.db.get(self.config.model, row_id)

    def get_by_code(self, code: str) -> Any | None:
        return self.db.scalar(select(self.config.model).where(self.config.model.code == code))

    def search(
        self, keyword: str | None = None, active: str = "active", offset: int = 0, limit: int = 50
    ) -> tuple[list[Any], int]:
        stmt: Select = select(self.config.model)
        count_stmt: Select = select(self.config.model.id)
        conditions = []
        if keyword:
            like = f"%{keyword}%"
            conditions.append(
                or_(*(getattr(self.config.model, col).ilike(like) for col in self.config.searchable_columns))
            )
        if active == "active":
            conditions.append(self.config.model.is_active.is_(True))
        elif active == "inactive":
            conditions.append(self.config.model.is_active.is_(False))
        for condition in conditions:
            stmt = stmt.where(condition)
            count_stmt = count_stmt.where(condition)
        for sort_name in self.config.default_sort:
            stmt = stmt.order_by(getattr(self.config.model, sort_name).asc().nulls_last())
        rows = list(self.db.scalars(stmt.offset(offset).limit(limit)))
        total = len(list(self.db.scalars(count_stmt)))
        return rows, total

    def add(self, row: Any) -> Any:
        self.db.add(row)
        self.db.flush()
        return row

