"""SchedulerService — 定时任务调度服务。

QTimer 每 30s tick，逐条检查 should_fire，dispatch 执行。
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal, Slot, QTimer

from kotonebot.app.profile import ProfileStore

from kaa.config.scheduler import ScheduleEntry, due_entries, read_scheduler, write_scheduler

if TYPE_CHECKING:
    from kaa.application.ui.controllers.tab_manager import TabManager
    from kaa.config.schema import KaaConfig
    from kaa.config.shared import KaaSharedSettings

logger = logging.getLogger(__name__)


class SchedulerService(QObject):
    """定时任务调度服务（主线程 QTimer tick）。"""

    entryTriggered = Signal(str, str)   # entry_id, profile_name
    entryFinished = Signal(str, str)    # entry_id, profile_name
    entrySkipped = Signal(str, str, str)  # entry_id, profile_name, reason
    entryFailed = Signal(str, str, str)  # entry_id, profile_name, error
    configChanged = Signal()

    def __init__(
        self,
        tab_manager: TabManager,
        store: ProfileStore[KaaConfig, KaaSharedSettings],
        clock: object | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._tab_manager = tab_manager
        self._store = store
        self._clock = clock  # 可注入时钟（测试用），默认 datetime.now
        self._busy: set[str] = set()  # 正在执行的 profile_name 集合
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._invalid_entries: list[str] = []  # profile 不存在的条目 id

    # ── 公开方法 ──────────────────────────────────────────────────────

    @Slot()
    def start(self) -> None:
        """启动定时器（30s 间隔）。

        作为 Slot 以便通过 ``QMetaObject.invokeMethod`` 从后台线程以
        QueuedConnection 投递到主线程执行，避免跨线程启动 QTimer。
        """
        self._validate_entries()
        self._timer.start(30_000)
        logger.info("SchedulerService started")

    def stop(self) -> None:
        """停止定时器。"""
        self._timer.stop()
        logger.info("SchedulerService stopped")

    def isProfileBusyByScheduler(self, profile_name: str) -> bool:
        """检查 profile 是否正在被调度器占用。"""
        return profile_name in self._busy

    # ── 内部 ──────────────────────────────────────────────────────────

    def _now(self) -> datetime:
        if self._clock is not None and hasattr(self._clock, 'now'):
            return self._clock.now()
        return datetime.now()

    def _validate_entries(self) -> None:
        """校验 entries 中的 profile_name 是否存在。"""
        config = read_scheduler(self._store)
        valid_profiles = set(self._store.list())
        self._invalid_entries = [
            e.id for e in config.entries
            if e.target not in valid_profiles
        ]

    def _tick(self) -> None:
        """主循环 tick（主线程 QTimer 回调）。"""
        now = self._now()
        config = read_scheduler(self._store)
        # profile 可被运行时新建 / 删除，每次 tick 重新校验，避免静默跳过被删条目。
        self._validate_entries()

        for entry in due_entries(config.entries, now):
            if entry.id in self._invalid_entries:
                continue

            # 同 profile 忙 → 跳过
            if self._tab_manager.is_profile_running(entry.target):
                self.entrySkipped.emit(entry.id, entry.target, '任务运行中')
                continue

            # 调度器自身忙 → 跳过
            if entry.target in self._busy:
                self.entrySkipped.emit(entry.id, entry.target, '调度器忙碌')
                continue

            # dispatch
            self._dispatch(entry)

    def _dispatch(self, entry: ScheduleEntry) -> None:
        """在后台线程执行 entry。"""
        self._busy.add(entry.target)
        self._mark_attempt(entry)
        self.entryTriggered.emit(entry.id, entry.target)

        def _run() -> None:
            session = None
            temporary = False
            try:
                # 复用已打开的 tab session；否则创建临时 session
                session = self._tab_manager.session_for_profile(entry.target)
                if session is None:
                    from kaa.application.ui.kaa_session import KaaSession
                    session = KaaSession(entry.target)
                    session.initialize()
                    temporary = True

                kaa = session.kaa
                ts = session.task_service
                if kaa is None or ts is None:
                    raise RuntimeError(f"No task_service for profile '{entry.target}'")

                request = kaa.make_request(tuple(kaa.catalog.resolve(kaa.config)))
                handle = session.runner.start(request)
                ts.attach_handle(handle)
                handle.wait()

                # 写回 last_run
                self._update_last_run(entry)
                self.entryFinished.emit(entry.id, entry.target)
            except Exception as exc:
                logger.exception("Scheduler dispatch failed for '%s'", entry.target)
                self.entryFailed.emit(entry.id, entry.target, str(exc))
            finally:
                if temporary and session is not None:
                    session.destroy()
                self._busy.discard(entry.target)

        threading.Thread(target=_run, daemon=True).start()

    def _mark_attempt(self, entry: ScheduleEntry) -> None:
        """记录尝试时间，无论成败，避免失败后的重试风暴。"""
        config = read_scheduler(self._store)
        for e in config.entries:
            if e.id == entry.id:
                e.last_attempt = self._now().isoformat()
                break
        write_scheduler(self._store, config)
        self.configChanged.emit()

    def _update_last_run(self, entry: ScheduleEntry) -> None:
        """更新 entry 的 last_run 并写盘。"""
        config = read_scheduler(self._store)
        for e in config.entries:
            if e.id == entry.id:
                e.last_run = self._now().isoformat()
                break
        write_scheduler(self._store, config)
        self.configChanged.emit()
