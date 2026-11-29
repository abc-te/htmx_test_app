"""add period protection and corrections

Revision ID: 0013_period_protection
Revises: 0012_table_periods
Create Date: 2026-12-01
"""

from alembic import op
import sqlalchemy as sa

revision = "0013_period_protection"
down_revision = "0012_table_periods"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "managed_table_period_protections",
        sa.Column(
            "table_id", sa.BigInteger(), sa.ForeignKey("managed_tables.id", ondelete="CASCADE"),
            primary_key=True, autoincrement=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
    )
    op.create_table(
        "period_corrections",
        sa.Column(
            "audit_log_id", sa.BigInteger(), sa.ForeignKey("audit_logs.id", ondelete="CASCADE"),
            primary_key=True, autoincrement=False,
        ),
        sa.Column("affected_from", sa.Date(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("period_corrections")
    op.drop_table("managed_table_period_protections")
