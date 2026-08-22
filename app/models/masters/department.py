from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.masters.base import MasterBaseMixin


class Department(MasterBaseMixin, Base):
    __tablename__ = "m_departments"

    parent_department_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    department_level: Mapped[int] = mapped_column(Integer, nullable=False)
