from dataclasses import dataclass


@dataclass
class ProcessInput:
    code: str
    name: str
    process_group: str | None = None
    description: str | None = None
    is_active: bool = True
    sort_order: int | None = None

