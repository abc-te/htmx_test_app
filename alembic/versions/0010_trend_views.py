"""add trend views

Revision ID: 0010_trend_views
Revises: 0009_proposal_snapshots
Create Date: 2026-11-30
"""

from alembic import op
import sqlalchemy as sa

revision = "0010_trend_views"
down_revision = "0009_proposal_snapshots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trend_views",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("table_id", sa.BigInteger(), sa.ForeignKey("managed_tables.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("month_column", sa.String(128), nullable=False),
        sa.Column("row_columns", sa.JSON(), nullable=False),
        sa.Column("numerator_column", sa.String(128), nullable=False),
        sa.Column("denominator_column", sa.String(128), nullable=False),
        sa.Column("standard_reference", sa.String(128), nullable=True),
        sa.Column("standard_table", sa.String(128), nullable=True),
        sa.Column("standard_key", sa.String(128), nullable=True),
        sa.Column("standard_result", sa.String(128), nullable=True),
        sa.Column("digits", sa.Integer(), nullable=False),
        sa.Column("warning_pct", sa.Numeric(6, 2), nullable=False),
        sa.Column("alert_pct", sa.Numeric(6, 2), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
    )
    op.create_index("ix_trend_views_table_id", "trend_views", ["table_id"])


def downgrade() -> None:
    op.drop_index("ix_trend_views_table_id", table_name="trend_views")
    op.drop_table("trend_views")
