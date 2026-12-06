"""kaa 的共享偏好模型。"""

from typing import Literal

from kotonebot.app.profile import SharedSettings
from kotonebot.app.profile.model import ConfigModel

SHARED_VERSION = 3
"""共享偏好的当前版本。"""


class MiscSettings(ConfigModel):
    """更新与游戏数据相关的杂项偏好。"""

    check_update: Literal['never', 'startup'] = 'startup'
    """检查更新的时机。"""
    auto_install_update: bool = True
    """是否自动安装更新。"""
    update_channel: Literal['release', 'beta'] = 'release'
    """更新渠道。"""
    game_data_check: Literal['manual', 'startup', 'daily', 'weekly'] = 'startup'
    """检查游戏数据更新的时机。"""
    game_data_auto_update: bool = True
    """是否自动下载游戏数据更新。"""
    game_data_last_checked: str | None = None
    """最近一次检查游戏数据的时间。"""
    game_data_pending_version: str | None = None
    """待安装的游戏数据版本。"""
    last_seen_changelog: str | None = None
    """最近一次已读的更新日志版本。"""


class KaaSharedSettings(SharedSettings):
    """kaa 的共享偏好。

    公共分节（档案列表、界面、遥测、通知、热键）由 kotonebot 提供，
    kaa 追加更新与游戏数据相关的 ``misc`` 分节。
    """

    version: int = SHARED_VERSION
    misc: MiscSettings = MiscSettings()
    """更新与游戏数据相关的杂项偏好。"""
