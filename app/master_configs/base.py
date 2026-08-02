from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ColumnConfig:
    name: str
    label: str
    editable: bool = True
    required: bool = False
    type: str = "text"
    max_length: int | None = None


@dataclass(frozen=True)
class MasterConfig:
    key: str
    display_name: str
    model: type[Any]
    columns: list[ColumnConfig]
    searchable_columns: list[str]
    default_sort: list[str]

    @property
    def editable_columns(self) -> list[ColumnConfig]:
        return [column for column in self.columns if column.editable]

