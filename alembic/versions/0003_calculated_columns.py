"""add calculated column metadata

Revision ID: 0003_calculated_columns
Revises: 0002_change_proposals
Create Date: 2026-08-10
"""

from alembic import op
import sqlalchemy as sa

revision = "0003_calculated_columns"
down_revision = "0002_change_proposals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "managed_columns",
        sa.Column("column_kind", sa.String(length=20), nullable=False, server_default="physical"),
    )
    op.add_column(
        "managed_columns",
        sa.Column("calculation_formula", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("managed_columns", "calculation_formula")
    op.drop_column("managed_columns", "column_kind")
