from app.master_configs.base import ColumnConfig, MasterConfig
from app.models.masters.product import Product

product_config = MasterConfig(
    key="products",
    display_name="製品マスタ",
    model=Product,
    columns=[
        ColumnConfig("code", "製品コード", required=True, max_length=64),
        ColumnConfig("name", "製品名", required=True, max_length=255),
        ColumnConfig("product_type", "製品区分", max_length=100),
        ColumnConfig("description", "説明", type="textarea"),
        ColumnConfig("is_active", "有効", required=True, type="checkbox"),
        ColumnConfig("sort_order", "表示順", type="number"),
    ],
    searchable_columns=["code", "name"],
    default_sort=["sort_order", "code"],
)

