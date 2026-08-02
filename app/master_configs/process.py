from app.master_configs.base import ColumnConfig, MasterConfig
from app.models.masters.process import Process

process_config = MasterConfig(
    key="processes",
    display_name="工程マスタ",
    model=Process,
    columns=[
        ColumnConfig("code", "工程コード", required=True, max_length=64),
        ColumnConfig("name", "工程名", required=True, max_length=255),
        ColumnConfig("process_group", "工程グループ", max_length=100),
        ColumnConfig("description", "説明", type="textarea"),
        ColumnConfig("is_active", "有効", required=True, type="checkbox"),
        ColumnConfig("sort_order", "表示順", type="number"),
    ],
    searchable_columns=["code", "name"],
    default_sort=["sort_order", "code"],
)

