from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.types import BigIntId


class InputRule(Base):
    __tablename__ = "input_rules"
    __table_args__ = (
        CheckConstraint("status in ('draft', 'active', 'disabled')", name="ck_input_rules_status"),
    )

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    table_id: Mapped[int] = mapped_column(
        ForeignKey("managed_tables.id", ondelete="CASCADE"), nullable=False, index=True
    )
    target_column_id: Mapped[int] = mapped_column(
        ForeignKey("managed_columns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    expression: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": version, "version_id_generator": False}
