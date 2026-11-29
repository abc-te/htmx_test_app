from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.types import BigIntId


class ManagedTable(Base):
    __tablename__ = "managed_tables"
    __table_args__ = (
        UniqueConstraint("schema_name", "physical_table_name", name="uq_managed_tables_schema_physical"),
        CheckConstraint(
            "status in ('draft', 'approved', 'deprecated')",
            name="ck_managed_tables_status",
        ),
    )

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    schema_name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    physical_table_name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    logical_table_name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    purpose: Mapped[str | None] = mapped_column(Text, nullable=True)
    owner_department: Mapped[str | None] = mapped_column(String(255), nullable=True)
    data_owner: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_system: Mapped[str | None] = mapped_column(String(255), nullable=True)
    update_frequency: Mapped[str | None] = mapped_column(String(100), nullable=True)
    related_systems: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="draft")
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": version, "version_id_generator": False}

    columns = relationship("ManagedColumn", back_populates="table", cascade="all, delete-orphan")
