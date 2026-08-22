from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.masters.base import MasterBaseMixin


class Equipment(MasterBaseMixin, Base):
    __tablename__ = "m_equipments"

    equipment_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    department_code: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
