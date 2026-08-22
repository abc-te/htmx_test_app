from sqlalchemy import Boolean, ForeignKey, JSON, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.types import BigIntId


class DataPermission(Base):
    __tablename__ = "data_permissions"
    __table_args__ = (
        UniqueConstraint("user_id", "table_id", name="uq_data_permissions_user_table"),
    )

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    table_id: Mapped[int] = mapped_column(
        ForeignKey("managed_tables.id", ondelete="CASCADE"), nullable=False, index=True
    )
    can_view: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    can_edit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    visible_columns: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    editable_columns: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
