"""add input rule violations

Revision ID: 0008_rule_violations
Revises: 0007_input_rules
Create Date: 2026-11-29
"""

from alembic import op
import sqlalchemy as sa

revision = "0008_rule_violations"
down_revision = "0007_input_rules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "input_rule_violations",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("rule_id", sa.BigInteger(), sa.ForeignKey("input_rules.id", ondelete="CASCADE"), nullable=False),
        sa.Column("table_id", sa.BigInteger(), sa.ForeignKey("managed_tables.id", ondelete="CASCADE"), nullable=False),
        sa.Column("row_key", sa.JSON(), nullable=False),
        sa.Column("row_key_hash", sa.String(64), nullable=False),
        sa.Column("result", sa.Text(), nullable=True),
        sa.Column("cause", sa.String(32), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("rule_id", "row_key_hash", name="uq_input_rule_violations_rule_row"),
    )
    op.create_index("ix_input_rule_violations_table_open", "input_rule_violations", ["table_id", "resolved_at"])
    op.create_table(
        "input_rule_checks",
        sa.Column(
            "rule_id", sa.BigInteger(), sa.ForeignKey("input_rules.id", ondelete="CASCADE"),
            primary_key=True, autoincrement=False,
        ),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("checked_rows", sa.Integer(), nullable=True),
        sa.Column("violation_count", sa.Integer(), nullable=True),
        sa.Column("marked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("input_rule_checks")
    op.drop_index("ix_input_rule_violations_table_open", table_name="input_rule_violations")
    op.drop_table("input_rule_violations")
