from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, JSON, Numeric, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.types import BigIntId


class TrendView(Base):
    """月ごとの推移の見せ方。値は「分子の合計 ÷ 分母の合計」で、保存せず毎回集計する。"""

    __tablename__ = "trend_views"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    table_id: Mapped[int] = mapped_column(
        ForeignKey("managed_tables.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    month_column: Mapped[str] = mapped_column(String(128), nullable=False)
    row_columns: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    numerator_column: Mapped[str] = mapped_column(String(128), nullable=False)
    denominator_column: Mapped[str] = mapped_column(String(128), nullable=False)
    # 標準との比較（任意）。row_columnsの1つを検索列として、今の標準を引く。
    standard_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    standard_table: Mapped[str | None] = mapped_column(String(128), nullable=True)
    standard_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    standard_result: Mapped[str | None] = mapped_column(String(128), nullable=True)
    digits: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    warning_pct: Mapped[float] = mapped_column(Numeric(6, 2), nullable=False, default=10)
    alert_pct: Mapped[float] = mapped_column(Numeric(6, 2), nullable=False, default=20)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": version, "version_id_generator": False}
