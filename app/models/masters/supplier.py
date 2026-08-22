from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.masters.base import MasterBaseMixin


class Supplier(MasterBaseMixin, Base):
    __tablename__ = "m_suppliers"

    supplier_type: Mapped[str] = mapped_column(String(100), nullable=False)
    contact_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
