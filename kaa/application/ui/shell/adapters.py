"""把 kaa 的配置、外观、定时与任务投影到外壳契约上。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Callable

from kotonebot.app.schedule import ScheduleEntry
from kotonebot.app.ui import ConfigAdapter, ScheduleStore, ScheduleTarget, TaskItem, TaskViewSource

from kaa.config.scheduler import read_scheduler, write_scheduler

if TYPE_CHECKING:
    from kotonebot.app.profile import ProfileStore

    from kaa.config.schema import KaaConfig
    from kaa.config.shared import KaaSharedSettings
    from kotonebot.app.ui.qt.tabs import TabRegistry

logger = logging.getLogger(__name__)


class KaaConfigAdapter(ConfigAdapter):
    """把 :class:`ProfileStore` 暴露为外壳的配置适配器。"""

    def __init__(self, store: 'ProfileStore[KaaConfig, KaaSharedSettings]') -> None:
        """
        :param store: kaa 的配置 store。
        """
        self._store = store

    def list(self) -> list[str]:
        return self._store.list()

    def read_raw(self, name: str) -> dict[str, Any]:
        return self._store.read_raw(name)

    def create(self, name: str) -> None:
        self._store.create(name)

    def remove(self, name: str) -> None:
        self._store.remove(name)

    def rename(self, old_name: str, new_name: str) -> None:
        self._store.rename(old_name, new_name)

    def read_shared(self) -> object:
        return self._store.read_shared()

    def write_shared(self, shared: object) -> None:
        self._store.write_shared(shared)  # type: ignore[arg-type]


class KaaAppearance:
    """从共享偏好读外观。"""

    def __init__(self, store: 'ProfileStore[KaaConfig, KaaSharedSettings]') -> None:
        """
        :param store: kaa 的配置 store。
        """
        self._store = store

    def _interface(self) -> Any:
        return self._store.read_shared().interface

    def window_style(self) -> str:
        return str(self._interface().window_style or '')

    def color_scheme(self) -> str:
        return str(self._interface().color_scheme or 'auto')

    def theme_color(self) -> str | None:
        return self._interface().theme_color

    def language(self) -> str:
        return str(self._interface().language or 'zh_CN')


class KaaScheduleStore(ScheduleStore):
    """``_scheduler.json`` 的读写。"""

    def __init__(self, store: 'ProfileStore[KaaConfig, KaaSharedSettings]') -> None:
        """
        :param store: kaa 的配置 store。
        """
        self._store = store

    def read(self) -> tuple[ScheduleEntry, ...]:
        return tuple(read_scheduler(self._store).entries)

    def write(self, entries: tuple[ScheduleEntry, ...]) -> None:
        config = read_scheduler(self._store)
        config.entries = list(entries)
        write_scheduler(self._store, config)


class KaaScheduleTarget(ScheduleTarget):
    """定时执行落到 tab 编排上。"""

    def __init__(self) -> None:
        self._tabs: 'TabRegistry | None' = None

    def attach(self, tabs: 'TabRegistry') -> None:
        """由入口在外壳建好后注入 tab 编排。

        :param tabs: tab 编排。
        """
        self._tabs = tabs

    def is_busy(self, profile_name: str) -> bool:
        if self._tabs is None:
            return True
        index = self._tabs.index_of(profile_name)
        if index < 0:
            return False
        runner = self._tabs.runCtrlAt(index)
        return bool(runner and (runner.isRunning or runner.isStopping))

    def start(self, profile_name: str, entry_id: str) -> None:
        if self._tabs is None:
            return
        index = self._tabs.index_of(profile_name)
        if index < 0:
            index = self._tabs.open(profile_name)
        runner = self._tabs.runCtrlAt(index)
        if runner is not None:
            logger.info('定时触发 %s（条目 %s）', profile_name, entry_id)
            runner.start_all()


class KaaTaskSource(TaskViewSource):
    """按当前 profile 的 ``tasks`` 分节投影任务列表。"""

    def __init__(
        self,
        store: 'ProfileStore[KaaConfig, KaaSharedSettings]',
        profile_getter: Callable[[], str],
    ) -> None:
        """
        :param store: kaa 的配置 store。
        :param profile_getter: 当前激活的 profile 名称。
        """
        self._store = store
        self._profile_getter = profile_getter

    def _profile(self) -> str:
        return self._profile_getter()

    def tasks(self) -> tuple[TaskItem, ...]:
        name = self._profile()
        if not name:
            return ()
        try:
            config = self._store.read(name, not_exist=None)
        except Exception:
            logger.exception('读取 profile 失败：%s', name)
            return ()
        if config is None:
            return ()
        dumped = config.tasks.model_dump()
        items: list[TaskItem] = []
        for task_id, payload in dumped.items():
            enabled = payload.get('enabled') if isinstance(payload, dict) else None
            items.append(TaskItem(id=task_id, name=task_id, enabled=enabled if isinstance(enabled, bool) else None))
        return tuple(items)

    def set_enabled(self, task_id: str, enabled: bool) -> None:
        name = self._profile()
        if not name:
            raise ValueError('没有激活的 profile。')
        config = self._store.read(name)
        section = getattr(config.tasks, task_id, None)
        if section is None or not hasattr(section, 'enabled'):
            raise ValueError(f"任务 '{task_id}' 没有启用开关。")
        setattr(section, 'enabled', enabled)
        self._store.write(name, config)
