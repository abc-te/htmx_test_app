"""add equipment department reference

Revision ID: 0004_equipment_department
Revises: 0003_calculated_columns
Create Date: 2026-08-10
"""

from alembic import op
import sqlalchemy as sa

revision = "0004_equipment_department"
down_revision = "0003_calculated_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("m_equipments"):
        return
    existing_columns = {column["name"] for column in inspector.get_columns("m_equipments")}
    if "department_code" not in existing_columns:
        op.add_column("m_equipments", sa.Column("department_code", sa.String(length=64), nullable=True))
    existing_indexes = {index["name"] for index in inspector.get_indexes("m_equipments")}
    if "ix_m_equipments_department_code" not in existing_indexes:
        op.create_index("ix_m_equipments_department_code", "m_equipments", ["department_code"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("m_equipments"):
        return
    existing_columns = {column["name"] for column in inspector.get_columns("m_equipments")}
    if "department_code" not in existing_columns:
        return
    existing_indexes = {index["name"] for index in inspector.get_indexes("m_equipments")}
    if "ix_m_equipments_department_code" in existing_indexes:
        op.drop_index("ix_m_equipments_department_code", table_name="m_equipments")
    op.drop_column("m_equipments", "department_code")
