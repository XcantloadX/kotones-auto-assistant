"""kaa 的会话：一个 profile 的 Kaa 实例与控制器集合。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Mapping

from kotonebot.app.ui import RunControl

from kaa.application.ui.kaa_session import KaaSession

if TYPE_CHECKING:
    from kotonebot.app.profile import ProfileStore
    from kotonebot.app.progress import ProgressHub

    from kaa.config.schema import KaaConfig
    from kaa.config.shared import KaaSharedSettings

logger = logging.getLogger(__name__)


class KaaRunControl(RunControl):
    """把 :class:`TaskService` 投影成外壳的运行控制面。"""

    def __init__(self, session: KaaSession) -> None:
        """
        :param session: kaa 会话。
        """
        self._session = session

    def _service(self) -> object | None:
        return self._session.task_service

    @property
    def is_running(self) -> bool:
        service = self._service()
        return bool(service and service.is_running())

    @property
    def is_paused(self) -> bool:
        service = self._service()
        if service is None:
            return False
        try:
            return bool(service.get_pause_status())
        except Exception:
            return False

    @property
    def is_stopping(self) -> bool:
        return False

    @property
    def current_task_name(self) -> str:
        return ''

    def start_all(self) -> None:
        service = self._service()
        if service is not None:
            service.start_all_tasks()

    def start_task(self, task_id: str) -> None:
        service = self._service()
        if service is not None:
            service.start_single_task(task_id)

    def stop(self) -> None:
        service = self._service()
        if service is not None:
            service.stop_tasks()

    def pause(self) -> None:
        service = self._service()
        if service is not None:
            service.request_pause()

    def resume(self) -> None:
        service = self._service()
        if service is not None:
            service.request_resume()


class KaaShellSession:
    """外壳视角下的一个 kaa 会话。"""

    def __init__(
        self,
        profile_name: str,
        store: 'ProfileStore[KaaConfig, KaaSharedSettings]',
        parent: object | None = None,
    ) -> None:
        """
        :param profile_name: profile 名称。
        :param store: 配置 store。
        :param parent: 供控制器挂靠的父对象。
        """
        self._profile_name = profile_name
        self._store = store
        self._parent = parent
        self._session = KaaSession(profile_name, store)
        self._run_control = KaaRunControl(self._session)
        self._controllers: dict[str, object] = {}
        self._owner: object | None = None
        """控制器缺省 C++ 父对象，保证经 QML 槽返回时不会被转移所有权。"""
        self._started = False

    @property
    def profile_name(self) -> str:
        return self._profile_name

    @property
    def kaa_session(self) -> KaaSession:
        """底层 kaa 会话。"""
        return self._session

    def start(self) -> None:
        """创建 Kaa 实例与控制器。"""
        if self._started:
            return
        self._session.initialize()
        from kaa.application.ui.controllers.log_bridge import LogBridge
        from kaa.application.ui.controllers.preferences_controller import PreferencesController
        from kaa.application.ui.controllers.produce_controller import ProduceController
        from kaa.application.ui.controllers.progress_bridge import ProgressBridge
        from kaa.application.ui.controllers.run_controller import RunController
        from kaa.application.ui.controllers.settings_controller import SettingsController
        from kaa.application.ui.controllers.update_controller import UpdateController

        parent = self._parent if hasattr(self._parent, 'deleteLater') else None
        if parent is None:
            # 没有 QObject 父对象时，PySide 会把「从槽里返回的 QObject」所有权
            # 交给 QML 侧；页面上再被销毁就会连带 delete 掉控制器，
            # 随后对同一对象的使用会直接触发 Qt 的 fail-fast 崩溃。
            if self._owner is None:
                from PySide6.QtCore import QObject

                self._owner = QObject()
            parent = self._owner
        run = RunController(self._session, parent)
        settings = SettingsController(self._session, parent)
        self._controllers.update(
            {
                'run': run,
                'settings': settings,
                'log': LogBridge(parent),
                'progress': ProgressBridge(self._session, parent),
                'produce': ProduceController(self._session, parent),
                'update': UpdateController(self._session, parent),
                'preferences': PreferencesController(self._store, parent),
            }
        )
        self._started = True

    def shutdown(self) -> None:
        """停止 Kaa 并清空引用。"""
        self._controllers.clear()
        self._session.destroy()
        self._started = False

    def run_control(self) -> RunControl:
        return self._run_control

    def controllers(self) -> Mapping[str, object]:
        return dict(self._controllers)
