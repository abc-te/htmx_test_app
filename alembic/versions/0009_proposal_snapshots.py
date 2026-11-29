"""add change proposal snapshots

Revision ID: 0009_proposal_snapshots
Revises: 0008_rule_violations
Create Date: 2026-11-29
"""

from alembic import op
import sqlalchemy as sa

revision = "0009_proposal_snapshots"
down_revision = "0008_rule_violations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "change_proposal_snapshots",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "proposal_id", sa.BigInteger(), sa.ForeignKey("change_proposals.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.CheckConstraint("kind in ('base', 'approved')", name="ck_change_proposal_snapshots_kind"),
        sa.UniqueConstraint("proposal_id", "kind", name="uq_change_proposal_snapshots_kind"),
    )


def downgrade() -> None:
    op.drop_table("change_proposal_snapshots")
