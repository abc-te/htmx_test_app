from datetime import date, datetime

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, Integer, JSON, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ManagedTablePeriod(Base):
    """適用開始日ごとに版の行を持つ表の、版を区別する列と期間の列。LOOKUPASOFで使う。"""

    __tablename__ = "managed_table_periods"

    table_id: Mapped[int] = mapped_column(
        ForeignKey("managed_tables.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    key_columns: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    from_column: Mapped[str] = mapped_column(String(128), nullable=False)
    to_column: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": version, "version_id_generator": False}

    @property
    def columns(self) -> set[str]:
        """版を1つに決めるために読む列。"""
        return {*self.key_columns, self.from_column, *([self.to_column] if self.to_column else [])}


class ManagedTablePeriodProtection(Base):
    """行があれば、適用が始まった版の変更を、理由を付けた管理者だけに許す。"""

    __tablename__ = "managed_table_period_protections"

    table_id: Mapped[int] = mapped_column(
        ForeignKey("managed_tables.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class PeriodCorrection(Base):
    """適用が始まった版を訂正した理由。変更前後の値は変更履歴にある。"""

    __tablename__ = "period_corrections"

    audit_log_id: Mapped[int] = mapped_column(
        ForeignKey("audit_logs.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    affected_from: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
