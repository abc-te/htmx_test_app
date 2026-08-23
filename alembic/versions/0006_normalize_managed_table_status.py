"""normalize managed table status

Revision ID: 0006_table_status
Revises: 0005_data_permissions
Create Date: 2026-08-23
"""

from alembic import op
import sqlalchemy as sa

revision = "0006_table_status"
down_revision = "0005_data_permissions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE managed_tables SET status = 'approved' "
            "WHERE status IN ('active', 'review')"
        )
    )
    op.create_check_constraint(
        "ck_managed_tables_status",
        "managed_tables",
        "status in ('draft', 'approved', 'deprecated')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_managed_tables_status",
        "managed_tables",
        type_="check",
    )
