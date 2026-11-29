from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.types import BigIntId


class ManagedColumn(Base):
    __tablename__ = "managed_columns"
    __table_args__ = (
        UniqueConstraint("table_id", "physical_column_name", name="uq_managed_columns_table_physical"),
    )

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    table_id: Mapped[int] = mapped_column(ForeignKey("managed_tables.id"), nullable=False, index=True)
    physical_column_name: Mapped[str] = mapped_column(String(128), nullable=False)
    logical_column_name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    data_type: Mapped[str] = mapped_column(String(100), nullable=False)
    column_kind: Mapped[str] = mapped_column(String(20), nullable=False, default="physical")
    calculation_formula: Mapped[str | None] = mapped_column(Text, nullable=True)
    data_length: Mapped[int | None] = mapped_column(Integer, nullable=True)
    numeric_precision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    numeric_scale: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_nullable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_primary_key: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_unique: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_foreign_key: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    foreign_table_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    foreign_column_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    default_value: Mapped[str | None] = mapped_column(String(255), nullable=True)
    input_format: Mapped[str | None] = mapped_column(String(255), nullable=True)
    unit: Mapped[str | None] = mapped_column(String(100), nullable=True)
    value_range: Mapped[str | None] = mapped_column(String(255), nullable=True)
    confidentiality_level: Mapped[str | None] = mapped_column(String(100), nullable=True)
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True)
    sort_order: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": version, "version_id_generator": False}

    table = relationship("ManagedTable", back_populates="columns")
    representative_values = relationship(
        "RepresentativeValue", back_populates="column", cascade="all, delete-orphan"
    )
