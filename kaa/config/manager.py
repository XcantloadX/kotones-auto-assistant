"""配置管理器：一个 profile 配置的唯一所有者。

全部读取方共享同一个 ``live`` 实例；UI 写入走 :meth:`apply_field` /
:meth:`apply_fields` / :meth:`save`（就地修改 + 写穿磁盘）或
:meth:`set_config`（整体替换）。运行链路通过 :meth:`snapshot` 取得
线程私有快照，保证一次运行期间配置不漂移。

本模块不依赖 Qt，供 CLI、运行时与 UI 层共用。
"""

from __future__ import annotations

import logging
from typing import Callable

from kotonebot.app.profile import ConfigIssue, ConfigValidationError, ProfileStore

from .schema import KaaConfig
from .shared import KaaSharedSettings
from .validation import validate_profile_config

logger = logging.getLogger(__name__)


def set_dot_path(obj: object, dot_path: str, value) -> None:
    """按 dot path 设置嵌套属性。"""
    parts = dot_path.split('.')
    for part in parts[:-1]:
        obj = getattr(obj, part)
    setattr(obj, parts[-1], value)


def get_dot_path(obj: object, dot_path: str):
    """按 dot path 读取嵌套属性。"""
    for part in dot_path.split('.'):
        obj = getattr(obj, part)
    return obj


def set_dict_path(d: dict, dot_path: str, value) -> None:
    """按 dot path 设置嵌套字典值。"""
    parts = dot_path.split('.')
    for part in parts[:-1]:
        d = d.setdefault(part, {})
    d[parts[-1]] = value


def get_dict_path(d: dict, dot_path: str):
    """按 dot path 读取嵌套字典值。"""
    for part in dot_path.split('.'):
        d = d[part]
    return d


class ConfigManager:
    """一个 profile 的配置所有权与写穿入口。

    :param name: profile 名称。
    :param store: 配置 store。
    """

    def __init__(
        self,
        name: str,
        store: ProfileStore[KaaConfig, KaaSharedSettings],
    ) -> None:
        self._name = name
        self._store = store
        self._live: KaaConfig = store.read(name, not_exist='create')
        self._listeners: list[Callable[[], None]] = []

    # ── 基本信息 ─────────────────────────────────────────────

    @property
    def name(self) -> str:
        """profile 名称。"""
        return self._name

    @property
    def store(self) -> ProfileStore[KaaConfig, KaaSharedSettings]:
        """底层配置 store。"""
        return self._store

    # ── 变更通知 ─────────────────────────────────────────────

    def add_listener(self, callback: Callable[[], None]) -> None:
        """注册配置变更监听器（重复注册同一回调会被去重）。"""
        if callback not in self._listeners:
            self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[], None]) -> None:
        """移除配置变更监听器。"""
        if callback in self._listeners:
            self._listeners.remove(callback)

    def _notify(self) -> None:
        for callback in list(self._listeners):
            callback()

    # ── 读取 ─────────────────────────────────────────────────

    @property
    def live(self) -> KaaConfig:
        """当前 live 配置（唯一可变实例）。"""
        return self._live

    def get_config(self) -> KaaConfig:
        """返回当前 live 配置。"""
        return self._live

    def snapshot(self) -> KaaConfig:
        """固化当前配置为线程私有快照。

        运行链路（任务解析、hooks、ContextVar、设备工厂）应只使用
        快照，运行期间的 UI 修改不影响正在进行的运行。
        """
        return self._live.model_copy(deep=True)

    def get_shared(self) -> KaaSharedSettings:
        """返回共享偏好（store 缓存中的最新对象）。"""
        return self._store.read_shared()

    def save_shared(self, shared: KaaSharedSettings) -> None:
        """将共享偏好写盘。"""
        self._store.write_shared(shared)

    # ── 写入 ─────────────────────────────────────────────────

    def set_config(self, config: KaaConfig, *, write: bool = False) -> None:
        """整体替换 live 配置。

        :param config: 新配置对象。
        :param write: 是否同时写盘。
        """
        self._live = config
        if write:
            self._store.write(self._name, config)
        self._notify()

    def replace(self, config: KaaConfig) -> None:
        """校验后整体替换 live 配置并写盘。"""
        self._raise_if_invalid(config)
        self._live = config
        self._store.write(self._name, config)
        self._notify()

    def apply_field(self, dot_path: str, value) -> None:
        """就地修改一个字段并写穿磁盘。不校验。"""
        set_dot_path(self._live, dot_path, value)
        self._store.write(self._name, self._live)
        self._notify()

    def apply_fields(self, items: list[tuple[str, object]]) -> None:
        """批量就地修改并一次写盘。不校验。"""
        for path, value in items:
            set_dot_path(self._live, path, value)
        self._store.write(self._name, self._live)
        self._notify()

    def save(self) -> None:
        """校验并将 live 配置写盘。"""
        self._raise_if_invalid(self._live)
        self._store.write(self._name, self._live)
        self._notify()
        logger.info("Configuration '%s' saved successfully.", self._name)

    def reload(self) -> None:
        """从磁盘重新加载 profile 并通知。"""
        self._live = self._store.read(self._name)
        self._notify()
        logger.info("Configuration '%s' reloaded from disk.", self._name)

    # ── 校验 ─────────────────────────────────────────────────

    def collect_issues(self, config: 'KaaConfig | None' = None) -> list[ConfigIssue]:
        """返回业务规则校验问题列表（不抛异常）。"""
        return validate_profile_config(config if config is not None else self._live)

    def validate(self, config: 'KaaConfig | None' = None) -> None:
        """校验给定对象（默认 live 配置）；存在 error 级问题时抛异常。"""
        self._raise_if_invalid(config if config is not None else self._live)

    def _raise_if_invalid(self, config: KaaConfig) -> None:
        errors = [i for i in validate_profile_config(config) if i.severity == 'error']
        if errors:
            raise ConfigValidationError(errors)
