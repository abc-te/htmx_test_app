"""add trend standard periods

Revision ID: 0011_trend_standard_periods
Revises: 0010_trend_views
Create Date: 2026-11-30
"""

from alembic import op
import sqlalchemy as sa

revision = "0011_trend_standard_periods"
down_revision = "0010_trend_views"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trend_standard_periods",
        sa.Column(
            "view_id", sa.BigInteger(), sa.ForeignKey("trend_views.id", ondelete="CASCADE"),
            primary_key=True, autoincrement=False,
        ),
        sa.Column("from_column", sa.String(128), nullable=False),
        sa.Column("to_column", sa.String(128), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("trend_standard_periods")
