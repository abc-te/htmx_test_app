"""add managed table periods

Revision ID: 0012_table_periods
Revises: 0011_trend_standard_periods
Create Date: 2026-11-30
"""

from alembic import op
import sqlalchemy as sa

revision = "0012_table_periods"
down_revision = "0011_trend_standard_periods"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "managed_table_periods",
        sa.Column(
            "table_id", sa.BigInteger(), sa.ForeignKey("managed_tables.id", ondelete="CASCADE"),
            primary_key=True, autoincrement=False,
        ),
        sa.Column("key_columns", sa.JSON(), nullable=False),
        sa.Column("from_column", sa.String(128), nullable=False),
        sa.Column("to_column", sa.String(128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("managed_table_periods")
