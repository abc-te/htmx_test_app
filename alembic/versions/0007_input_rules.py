"""add input rules

Revision ID: 0007_input_rules
Revises: 0006_table_status
Create Date: 2026-11-29
"""

from alembic import op
import sqlalchemy as sa

revision = "0007_input_rules"
down_revision = "0006_table_status"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "input_rules",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("table_id", sa.BigInteger(), sa.ForeignKey("managed_tables.id", ondelete="CASCADE"), nullable=False),
        sa.Column("target_column_id", sa.BigInteger(), sa.ForeignKey("managed_columns.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("expression", sa.Text(), nullable=False),
        sa.Column("message", sa.String(255), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.CheckConstraint("status in ('draft', 'active', 'disabled')", name="ck_input_rules_status"),
    )
    op.create_index("ix_input_rules_table_id", "input_rules", ["table_id"])
    op.create_index("ix_input_rules_target_column_id", "input_rules", ["target_column_id"])


def downgrade() -> None:
    op.drop_index("ix_input_rules_target_column_id", table_name="input_rules")
    op.drop_index("ix_input_rules_table_id", table_name="input_rules")
    op.drop_table("input_rules")
