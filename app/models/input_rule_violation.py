from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.types import BigIntId


class InputRuleViolation(Base):
    """有効な入力ルールに違反している行。直ると resolved_at を記録する。"""

    __tablename__ = "input_rule_violations"
    __table_args__ = (
        UniqueConstraint("rule_id", "row_key_hash", name="uq_input_rule_violations_rule_row"),
        Index("ix_input_rule_violations_table_open", "table_id", "resolved_at"),
    )

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    rule_id: Mapped[int] = mapped_column(ForeignKey("input_rules.id", ondelete="CASCADE"), nullable=False)
    table_id: Mapped[int] = mapped_column(ForeignKey("managed_tables.id", ondelete="CASCADE"), nullable=False)
    row_key: Mapped[dict] = mapped_column(JSON, nullable=False)
    row_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # 検出時の計算結果（管理者だけに表示する）。
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    cause: Mapped[str] = mapped_column(String(32), nullable=False)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class InputRuleCheck(Base):
    """ルールごとの、全行の検査の状況。marked_atがchecked_at以降なら再検査が必要。"""

    __tablename__ = "input_rule_checks"

    rule_id: Mapped[int] = mapped_column(
        ForeignKey("input_rules.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    checked_rows: Mapped[int | None] = mapped_column(Integer, nullable=True)
    violation_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    marked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
