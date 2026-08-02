from dataclasses import dataclass


@dataclass
class EquipmentInput:
    code: str
    name: str
    equipment_type: str | None = None
    location: str | None = None
    description: str | None = None
    is_active: bool = True
    sort_order: int | None = None

