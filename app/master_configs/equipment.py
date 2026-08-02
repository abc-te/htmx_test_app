from app.master_configs.base import ColumnConfig, MasterConfig
from app.models.masters.equipment import Equipment

equipment_config = MasterConfig(
    key="equipments",
    display_name="設備マスタ",
    model=Equipment,
    columns=[
        ColumnConfig("code", "設備コード", required=True, max_length=64),
        ColumnConfig("name", "設備名", required=True, max_length=255),
        ColumnConfig("equipment_type", "設備区分", max_length=100),
        ColumnConfig("location", "設置場所", max_length=255),
        ColumnConfig("description", "説明", type="textarea"),
        ColumnConfig("is_active", "有効", required=True, type="checkbox"),
        ColumnConfig("sort_order", "表示順", type="number"),
    ],
    searchable_columns=["code", "name"],
    default_sort=["sort_order", "code"],
)

