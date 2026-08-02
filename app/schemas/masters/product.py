from dataclasses import dataclass


@dataclass
class ProductInput:
    code: str
    name: str
    product_type: str | None = None
    description: str | None = None
    is_active: bool = True
    sort_order: int | None = None

