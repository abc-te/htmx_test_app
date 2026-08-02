from app.master_configs.base import MasterConfig
from app.master_configs.equipment import equipment_config
from app.master_configs.process import process_config
from app.master_configs.product import product_config

_CONFIGS: dict[str, MasterConfig] = {
    config.key: config for config in [product_config, process_config, equipment_config]
}


def get_master_config(master_name: str) -> MasterConfig | None:
    return _CONFIGS.get(master_name)


def list_master_configs() -> list[MasterConfig]:
    return list(_CONFIGS.values())

