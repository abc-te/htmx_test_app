from datetime import datetime

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.types import BigIntId


class ChangeProposal(Base):
    __tablename__ = "change_proposals"
    __table_args__ = (
        CheckConstraint(
            "status in ('draft', 'review', 'approved', 'applied', 'rejected')",
            name="ck_change_proposals_status",
        ),
    )

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    table_id: Mapped[int] = mapped_column(ForeignKey("managed_tables.id"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="draft", index=True)
    proposal_data: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    applied_revision: Mapped[str | None] = mapped_column(String(128), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": version, "version_id_generator": False}

    applications = relationship(
        "MigrationApplication", back_populates="proposal", cascade="all, delete-orphan"
    )


class MigrationApplication(Base):
    __tablename__ = "migration_applications"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    proposal_id: Mapped[int] = mapped_column(ForeignKey("change_proposals.id"), nullable=False, index=True)
    revision_id: Mapped[str] = mapped_column(String(128), nullable=False)
    environment: Mapped[str] = mapped_column(String(100), nullable=False, default="production")
    applied_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    proposal = relationship("ChangeProposal", back_populates="applications")


class ChangeProposalSnapshot(Base):
    """変更案に付けて残す内容。baseは比較元の定義、approvedは承認時の差分とSQL。"""

    __tablename__ = "change_proposal_snapshots"
    __table_args__ = (
        CheckConstraint("kind in ('base', 'approved')", name="ck_change_proposal_snapshots_kind"),
        UniqueConstraint("proposal_id", "kind", name="uq_change_proposal_snapshots_kind"),
    )

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    proposal_id: Mapped[int] = mapped_column(
        ForeignKey("change_proposals.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    data: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
