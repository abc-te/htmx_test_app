from typing import Any

from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models.managed_column import ManagedColumn
from app.models.managed_table import ManagedTable
from app.models.representative_value import RepresentativeValue


class ManagedTableRepository:
    def __init__(self, db: Session):
        self.db = db

    def get(self, table_id: int) -> ManagedTable | None:
        return self.db.get(ManagedTable, table_id)

    def get_with_columns(self, table_id: int) -> ManagedTable | None:
        return self.db.scalar(
            select(ManagedTable)
            .options(selectinload(ManagedTable.columns))
            .where(ManagedTable.id == table_id)
        )

    def get_by_identity(self, schema_name: str, physical_table_name: str) -> ManagedTable | None:
        return self.db.scalar(
            select(ManagedTable).where(
                ManagedTable.schema_name == schema_name,
                ManagedTable.physical_table_name == physical_table_name,
            )
        )

    def search(
        self,
        keyword: str | None = None,
        schema_name: str | None = None,
        status: str | None = None,
        active: str = "active",
    ) -> list[ManagedTable]:
        stmt: Select = select(ManagedTable)
        if keyword:
            like = f"%{keyword}%"
            stmt = stmt.where(
                or_(
                    ManagedTable.schema_name.ilike(like),
                    ManagedTable.physical_table_name.ilike(like),
                    ManagedTable.logical_table_name.ilike(like),
                    ManagedTable.description.ilike(like),
                )
            )
        if schema_name:
            stmt = stmt.where(ManagedTable.schema_name == schema_name)
        if status:
            stmt = stmt.where(ManagedTable.status == status)
        if active == "active":
            stmt = stmt.where(ManagedTable.is_active.is_(True))
        elif active == "inactive":
            stmt = stmt.where(ManagedTable.is_active.is_(False))
        return list(self.db.scalars(stmt.order_by(ManagedTable.schema_name, ManagedTable.physical_table_name)))

    def add(self, row: ManagedTable) -> ManagedTable:
        self.db.add(row)
        self.db.flush()
        return row


class ManagedColumnRepository:
    def __init__(self, db: Session):
        self.db = db

    def get(self, column_id: int) -> ManagedColumn | None:
        return self.db.get(ManagedColumn, column_id)

    def get_by_identity(self, table_id: int, physical_column_name: str) -> ManagedColumn | None:
        return self.db.scalar(
            select(ManagedColumn).where(
                ManagedColumn.table_id == table_id,
                ManagedColumn.physical_column_name == physical_column_name,
            )
        )

    def list_by_table(self, table_id: int, active: str = "active") -> list[ManagedColumn]:
        stmt = select(ManagedColumn).where(ManagedColumn.table_id == table_id)
        if active == "active":
            stmt = stmt.where(ManagedColumn.is_active.is_(True))
        elif active == "inactive":
            stmt = stmt.where(ManagedColumn.is_active.is_(False))
        return list(self.db.scalars(stmt.order_by(ManagedColumn.sort_order.asc().nulls_last(), ManagedColumn.id)))

    def list_active_foreign_keys(self) -> list[ManagedColumn]:
        return list(
            self.db.scalars(
                select(ManagedColumn)
                .options(selectinload(ManagedColumn.table))
                .where(
                    ManagedColumn.is_active.is_(True),
                    ManagedColumn.is_foreign_key.is_(True),
                )
                .order_by(ManagedColumn.table_id, ManagedColumn.sort_order.asc().nulls_last(), ManagedColumn.id)
            )
        )

    def add(self, row: ManagedColumn) -> ManagedColumn:
        self.db.add(row)
        self.db.flush()
        return row


class RepresentativeValueRepository:
    def __init__(self, db: Session):
        self.db = db

    def get(self, value_id: int) -> RepresentativeValue | None:
        return self.db.get(RepresentativeValue, value_id)

    def get_by_identity(self, column_id: int, value: str) -> RepresentativeValue | None:
        return self.db.scalar(
            select(RepresentativeValue).where(
                RepresentativeValue.column_id == column_id,
                RepresentativeValue.value == value,
            )
        )

    def list_by_column(self, column_id: int, active: str = "active") -> list[RepresentativeValue]:
        stmt = select(RepresentativeValue).where(RepresentativeValue.column_id == column_id)
        if active == "active":
            stmt = stmt.where(RepresentativeValue.is_active.is_(True))
        elif active == "inactive":
            stmt = stmt.where(RepresentativeValue.is_active.is_(False))
        return list(self.db.scalars(stmt.order_by(RepresentativeValue.sort_order.asc().nulls_last(), RepresentativeValue.id)))

    def add(self, row: RepresentativeValue) -> RepresentativeValue:
        self.db.add(row)
        self.db.flush()
        return row
