"""add table and column data permissions

Revision ID: 0005_data_permissions
Revises: 0004_equipment_department
Create Date: 2026-08-10
"""

from alembic import op
import sqlalchemy as sa

revision = "0005_data_permissions"
down_revision = "0004_equipment_department"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "data_permissions",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("table_id", sa.BigInteger(), sa.ForeignKey("managed_tables.id", ondelete="CASCADE"), nullable=False),
        sa.Column("can_view", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("can_edit", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("visible_columns", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("editable_columns", sa.JSON(), nullable=False, server_default="[]"),
        sa.UniqueConstraint("user_id", "table_id", name="uq_data_permissions_user_table"),
    )
    op.create_index("ix_data_permissions_user_id", "data_permissions", ["user_id"])
    op.create_index("ix_data_permissions_table_id", "data_permissions", ["table_id"])

    # Preserve the old readonly behavior: existing users can still see all current tables.
    op.execute(
        sa.text(
            """
            INSERT INTO data_permissions
                (user_id, table_id, can_view, can_edit, visible_columns, editable_columns)
            SELECT u.id, t.id, true, false, '[]', '[]'
              FROM users u
              CROSS JOIN managed_tables t
             WHERE u.role = 'readonly' AND t.is_active = true
            """
        )
    )


def downgrade() -> None:
    op.drop_index("ix_data_permissions_table_id", table_name="data_permissions")
    op.drop_index("ix_data_permissions_user_id", table_name="data_permissions")
    op.drop_table("data_permissions")
