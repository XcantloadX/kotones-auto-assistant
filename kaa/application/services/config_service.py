"""Qt 侧的配置服务：ConfigManager 的 UI 适配层。

所有权与写穿逻辑在 :class:`kaa.config.manager.ConfigManager`（Qt-free）；
本类只负责把管理器的变更回调桥接成 Qt 信号，供 QML 控制器订阅。
"""

import logging

from PySide6.QtCore import QObject, Signal
from typing_extensions import deprecated

from kotonebot.app.profile import ConfigIssue

from kaa.config.manager import (
    ConfigManager,
    get_dict_path,
    get_dot_path,
    set_dict_path,
)

__all__ = [
    'ConfigService',
    'ConfigSignalBus',
    'set_dot_path',
    'get_dot_path',
    'set_dict_path',
    'get_dict_path',
]
from kaa.config.schema import KaaConfig
from kaa.config.shared import KaaSharedSettings

logger = logging.getLogger(__name__)


class ConfigSignalBus(QObject):
    """信号总线，惰性构造在 GUI 线程，使信号 affinity 天然正确。"""
    configChanged = Signal()


class ConfigService:
    """ConfigManager 的 Qt 适配层。不持有配置状态。"""

    def __init__(self, manager: ConfigManager):
        self._manager = manager
        self._bus: ConfigSignalBus | None = None
        self._manager.add_listener(self._on_manager_changed)

    def _on_manager_changed(self) -> None:
        if self._bus is not None:
            self._bus.configChanged.emit()

    @property
    def manager(self) -> ConfigManager:
        """底层配置管理器（所有权所在）。"""
        return self._manager

    def bus(self) -> ConfigSignalBus:
        """惰性构造 ConfigSignalBus。首次调用应在 GUI 线程，affinity 自动正确。"""
        if self._bus is None:
            self._bus = ConfigSignalBus()
        return self._bus

    def load(self):
        """从磁盘加载 profile，若不存在则创建默认值。"""
        self._manager.reload()

    def reload(self):
        """从磁盘重新加载 profile。"""
        self._manager.reload()
        logger.info("Configuration reloaded from disk.")

    def set_config(self, config: KaaConfig) -> None:
        """设置当前内存中的 profile 配置（不写盘）。"""
        self._manager.set_config(config)

    def get_config(self) -> KaaConfig:
        """返回当前 profile 配置。"""
        return self._manager.get_config()

    # 兼容旧调用方
    @deprecated("use get_config() instead")
    def get_options(self) -> KaaConfig:
        return self.get_config()

    @deprecated("use get_config() instead")
    def get_current_user_config(self) -> KaaConfig:
        return self.get_config()

    def get_shared(self) -> KaaSharedSettings:
        """返回 _shared.json 配置（含 misc）。"""
        return self._manager.get_shared()

    def save_shared(self, shared: KaaSharedSettings) -> None:
        """将 shared config 写入磁盘。"""
        self._manager.save_shared(shared)
        logger.info("Shared configuration saved successfully.")

    def snapshot(self) -> KaaConfig:
        """固化当前配置为线程私有快照。"""
        return self._manager.snapshot()

    def apply_field(self, dot_path: str, value) -> None:
        """即时写入：就地改 + 写盘 + emit。不校验。"""
        self._manager.apply_field(dot_path, value)

    def apply_fields(self, items: list[tuple[str, object]]) -> None:
        """批量即时写入：一次写盘 + 一次 emit。"""
        self._manager.apply_fields(items)

    def save(self):
        """校验并将当前配置写入磁盘。"""
        self._manager.save()
        logger.info("Configuration '%s' saved successfully.", self._manager.name)

    def collect_issues(self, config: KaaConfig | None = None) -> list[ConfigIssue]:
        """返回业务规则校验问题列表（不抛异常）。

        :param config: 待校验对象；为 None 时校验 live config。
        :return: ConfigIssue 列表，为空表示无问题。
        """
        return self._manager.collect_issues(config)

    def validate(self, config: KaaConfig | None = None) -> None:
        """校验给定对象（默认 live config）；存在 error 级问题时抛 ConfigValidationError。"""
        self._manager.validate(config)
