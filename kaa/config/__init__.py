from kotonebot.app.profile import MigrationMessage, ProfileLoadError, get_deferred_messages

from .schema import (
    KaaConfig,
    PurchaseConfig,
    ActivityFundsConfig,
    PresentsConfig,
    AssignmentConfig,
    ContestConfig,
    ProduceConfig,
    MissionRewardConfig,
    ClubRewardConfig,
    UpgradeSupportCardConfig,
    CapsuleToysConfig,
    TraceConfig,
    StartGameConfig,
    EndGameConfig,
    IdleModeConfig,
    CONFIG_VERSION_CODE,
)
from .shared import KaaSharedSettings, MiscSettings
from .const import (
    ConfigEnum,
    Priority,
    APShopItems,
    DailyMoneyShopItems,
    ProduceAction,
)
from ..kaa_context import conf

# 配置迁移链
from .migrations import migration_chain

# 配置 store
from .store import create_store

# 卡组配置
from .deck import CardDeck, CardDeckManager
from .deck_defaults import DEFAULT_DECKS, get_default_deck

__all__ = [
    # schema 导出
    "KaaConfig",
    "PurchaseConfig",
    "ActivityFundsConfig",
    "PresentsConfig",
    "AssignmentConfig",
    "ContestConfig",
    "ProduceConfig",
    "MissionRewardConfig",
    "ClubRewardConfig",
    "UpgradeSupportCardConfig",
    "CapsuleToysConfig",
    "TraceConfig",
    "StartGameConfig",
    "EndGameConfig",
    "IdleModeConfig",
    "CONFIG_VERSION_CODE",
    # shared 导出
    "KaaSharedSettings",
    "MiscSettings",
    "conf",
    # const 导出
    "ConfigEnum",
    "Priority",
    "APShopItems",
    "DailyMoneyShopItems",
    "ProduceAction",
    # 迁移导出
    "migration_chain",
    "get_deferred_messages",
    "MigrationMessage",
    "ProfileLoadError",
    # store 导出
    "create_store",
    # deck 导出
    "CardDeck",
    "CardDeckManager",
    "DEFAULT_DECKS",
    "get_default_deck",
]
