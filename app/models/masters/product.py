from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.masters.base import MasterBaseMixin


class Product(MasterBaseMixin, Base):
    __tablename__ = "m_products"

    product_type: Mapped[str | None] = mapped_column(String(100), nullable=True)

