"""change proposals

Revision ID: 0002_change_proposals
Revises: 0001_initial
Create Date: 2026-08-03
"""

from alembic import op
import sqlalchemy as sa

revision = "0002_change_proposals"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "change_proposals",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("table_id", sa.BigInteger(), sa.ForeignKey("managed_tables.id"), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(40), nullable=False, server_default="draft"),
        sa.Column("proposal_data", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by", sa.BigInteger(), nullable=True),
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_by", sa.BigInteger(), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_by", sa.BigInteger(), nullable=True),
        sa.Column("applied_revision", sa.String(128), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.CheckConstraint(
            "status in ('draft', 'review', 'approved', 'applied', 'rejected')",
            name="ck_change_proposals_status",
        ),
    )
    op.create_index("ix_change_proposals_table_id", "change_proposals", ["table_id"])
    op.create_index("ix_change_proposals_status", "change_proposals", ["status"])

    op.create_table(
        "migration_applications",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("proposal_id", sa.BigInteger(), sa.ForeignKey("change_proposals.id"), nullable=False),
        sa.Column("revision_id", sa.String(128), nullable=False),
        sa.Column("environment", sa.String(100), nullable=False, server_default="production"),
        sa.Column("applied_by", sa.BigInteger(), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("notes", sa.Text(), nullable=True),
    )
    op.create_index("ix_migration_applications_proposal_id", "migration_applications", ["proposal_id"])


def downgrade() -> None:
    op.drop_index("ix_migration_applications_proposal_id", table_name="migration_applications")
    op.drop_table("migration_applications")
    op.drop_index("ix_change_proposals_status", table_name="change_proposals")
    op.drop_index("ix_change_proposals_table_id", table_name="change_proposals")
    op.drop_table("change_proposals")
