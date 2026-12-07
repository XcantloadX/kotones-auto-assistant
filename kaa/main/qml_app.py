"""QML 入口模块。

多 Profile 架构：
- TabManager 管理多 profile tab 生命周期（每个 tab 一个 KaaSession）
- 启动时显示 Splash，后台完成游戏数据更新后恢复 tabs
"""

import logging
import signal
import sys
import threading
from importlib.metadata import version as pkg_version, PackageNotFoundError
from typing import cast
from pathlib import Path
from PySide6.QtCore import Qt, QObject, Property, Signal, Slot
from kaa.application.core.hotkeys import HotkeyManager
from kaa.application.ui.controllers import (
    ProfileStoreBackend,
    AppThemeController,
)
from kaa.application.ui.controllers.schedule_controller import ScheduleController
from kaa.application.ui.controllers.game_data_controller import GameDataUpdateController
from kaa.application.ui.controllers.preferences_controller import PreferencesController
from kaa.application.ui.controllers.telemetry_consent_controller import TelemetryConsentController
from kaa.application.ui.controllers.notice_backend import NoticeBackend
from kaa.config.store import create_store
from kaa.util.progress import ProgressAggregator
from PySide6.QtGui import QColor, QFont, QIcon, QPalette
from PySide6.QtWidgets import QApplication
from PySide6.QtQuickControls2 import QQuickStyle

logger = logging.getLogger(__name__)

_UI_DIR = Path(__file__).resolve().parent.parent / "application" / "ui"
_QML_DIR = _UI_DIR / "qml"
_ICON_PATH = _UI_DIR / "icon.png"

try:
    _APP_VERSION = pkg_version("ksaa")
except PackageNotFoundError:
    _APP_VERSION = "dev"


# ── Background worker ──────────────────────────────────────────────


class _SplashBridge(QObject):
    """Python↔QML 通信桥，同时作为 worker signal 的接收端（Slot）。

    通过 ``engine.rootContext().setContextProperty("splash", bridge)`` 暴露给 QML。
    下载进度的 EMA 速度计算与节流刷新复用 :class:`kaa.util.progress.ProgressAggregator`。
    """

    statusTextChanged          = Signal(str)
    gameDataCheckingChanged    = Signal(bool)
    gameDataDownloadingChanged = Signal(bool)
    gameDataSkippableChanged   = Signal(bool)
    downloadFilesChanged       = Signal(list)
    showChangelogDialog   = Signal(str, str)
    showMigrationDialog   = Signal(list)
    readyChanged          = Signal(bool)

    def __init__(self, store) -> None:
        super().__init__()
        self._store = store
        self._status_text       = "正在初始化…"
        self._gd_checking       = False
        self._gd_downloading    = False
        self._gd_skippable      = False
        self._cancel_event      = threading.Event()
        self._download_files: list = []
        self._agg = ProgressAggregator()
        self._ready: bool = False

    # ── Qt Properties ──────────────────────────────────────────────

    def _get_status_text(self) -> str:
        return self._status_text

    def _set_status_text(self, v: str) -> None:
        if self._status_text != v:
            self._status_text = v
            self.statusTextChanged.emit(v)

    def _get_game_data_checking(self) -> bool:
        return self._gd_checking

    def _set_game_data_checking(self, v: bool) -> None:
        if self._gd_checking != v:
            self._gd_checking = v
            self.gameDataCheckingChanged.emit(v)

    def _get_game_data_downloading(self) -> bool:
        return self._gd_downloading

    def _set_game_data_downloading(self, v: bool) -> None:
        if self._gd_downloading != v:
            self._gd_downloading = v
            self.gameDataDownloadingChanged.emit(v)

    def _get_game_data_skippable(self) -> bool:
        return self._gd_skippable

    def _set_game_data_skippable(self, v: bool) -> None:
        if self._gd_skippable != v:
            self._gd_skippable = v
            self.gameDataSkippableChanged.emit(v)

    def _get_download_files(self) -> list:
        return self._download_files

    def _set_download_files(self, v: list) -> None:
        self._download_files = v
        self.downloadFilesChanged.emit(v)

    statusText          = Property(str,  _get_status_text,             _set_status_text,             notify=statusTextChanged)
    gameDataChecking    = Property(bool, _get_game_data_checking,    _set_game_data_checking,    notify=gameDataCheckingChanged)
    gameDataDownloading = Property(bool, _get_game_data_downloading, _set_game_data_downloading, notify=gameDataDownloadingChanged)
    gameDataSkippable   = Property(bool, _get_game_data_skippable,   _set_game_data_skippable,   notify=gameDataSkippableChanged)
    downloadFiles       = Property(list, _get_download_files,        _set_download_files,        notify=downloadFilesChanged)

    def _get_ready(self) -> bool:
        return self._ready

    def _set_ready(self, v: bool) -> None:
        if self._ready != v:
            self._ready = v
            self.readyChanged.emit(v)

    ready          = Property(bool, _get_ready,             _set_ready,             notify=readyChanged)
    appVersion     = Property(str,  lambda self: _APP_VERSION, constant=True)
    iconPath       = Property(str,  lambda self: str(_ICON_PATH).replace("\\", "/"), constant=True)

    def _check_and_show_changelog(self) -> None:
        try:
            from kaa.application.services.update_service import get_changelogs_since

            shared = self._store.read_shared()
            if shared.misc.last_seen_changelog != _APP_VERSION:
                text = get_changelogs_since(shared.misc.last_seen_changelog)
                if text:
                    self.showChangelogDialog.emit(_APP_VERSION, text)
        except Exception:
            logger.debug("Failed to check changelog version.", exc_info=True)

    def _check_and_show_migration(self) -> None:
        try:
            from kaa.config import get_deferred_messages

            messages = get_deferred_messages()
            if messages:
                data = [
                    {
                        "text": msg.text,
                        "level": msg.level,
                        "oldVersion": msg.old_version or "",
                        "newVersion": msg.new_version or "",
                    }
                    for msg in messages
                ]
                self.showMigrationDialog.emit(data)
        except Exception:
            logger.debug("Failed to check migration messages.", exc_info=True)

    @Slot()
    def onChangelogDismissed(self) -> None:
        try:
            shared = self._store.read_shared()
            shared.misc.last_seen_changelog = _APP_VERSION
            self._store.write_shared(shared)
        except Exception:
            logger.debug("Failed to save last_seen_changelog.", exc_info=True)

    @Slot(str)
    def onStatusChanged(self, text: str) -> None:
        self._set_status_text(text)

    @Slot()
    def onGameDataChecking(self) -> None:
        self._cancel_event.clear()
        self._set_game_data_checking(True)
        self._set_game_data_downloading(False)
        self._set_game_data_skippable(False)
        self._set_status_text("正在检查游戏资源…")

    @Slot(bool)
    def onGameDataDownloading(self, skippable: bool) -> None:
        self._set_game_data_checking(False)
        self._set_game_data_downloading(True)
        self._set_game_data_skippable(skippable)
        self._set_status_text(
            "正在更新游戏资源…" if skippable else "首次下载游戏资源，请稍候…"
        )

    @Slot()
    def skipGameDataUpdate(self) -> None:
        if self._gd_skippable:
            self._cancel_event.set()

    @Slot()
    def onGameDataFinished(self) -> None:
        self._flush_progress()
        self._set_game_data_checking(False)
        self._set_game_data_downloading(False)
        self._set_game_data_skippable(False)
        self._agg.clear()

    @Slot(str, int, int)
    def onFileProgress(self, name: str, downloaded: int, total: int) -> None:
        self._agg.update(name, downloaded, total)
        files = self._agg.flush()
        if files is not None:
            self._set_download_files(files)

    def _flush_progress(self) -> None:
        files = self._agg.force_flush()
        if files is not None:
            self._set_download_files(files)


def _startup_task(
    bridge: _SplashBridge,
    store,
    tab_manager,
    hotkey_mgr: HotkeyManager,
    game_data_ctrl: GameDataUpdateController,
) -> None:
    """后台线程入口：应用 staging → 完整性校验 → (阻塞更新) → 还原 tabs → 就绪。"""
    # ── Step 0: 应用 pending staging ────────────────────────────────
    try:
        from kaa.game_data.updater import apply_pending
        if apply_pending(store):
            bridge.onStatusChanged("正在应用游戏数据更新…")
            logger.info("Applied pending game data staging.")
    except BaseException:
        logger.exception("Failed to apply pending staging.")

    # ── Step 1: 轻量完整性校验 ───────────────────────────────────
    from kaa.game_data.updater import check_data_integrity
    needs_blocking = not check_data_integrity()

    if needs_blocking:
        # 阻塞更新（增量修复，立即替换）— 数据不完整时强制
        outcome = None
        try:
            from kaa.game_data.updater import GameDataNetworkError, GameDataUpdater
            bridge.onStatusChanged("正在检查游戏资源…")
            updater = GameDataUpdater(store, cancel=bridge._cancel_event)
            outcome = updater.check_and_update(
                progress_cb=None,
                file_progress_cb=lambda name, dl, total: bridge.onFileProgress(name, dl, total),
                check_started_cb=bridge.onGameDataChecking,
                download_started_cb=bridge.onGameDataDownloading,
            )
            bridge.onGameDataFinished()
            logger.info("Blocking game data check finished: %s", outcome.value)
        except GameDataNetworkError as e:
            # 弱网/镜像抖动：友好提示并继续启动（若已有可用基线仍可运行），
            # 不上报为错误 issue。
            logger.warning("Blocking game data update failed due to network: %s", e)
            bridge.onStatusChanged("网络连接不稳定，暂时无法更新游戏资源，将使用本地数据启动。")
            bridge.onGameDataFinished()
        except BaseException:
            logger.exception("Blocking game data update failed; continuing.")
            bridge.onGameDataFinished()

        # 阻塞更新后构建图像索引
        try:
            from kaa.image_db.prebuild import ensure_all_image_dbs_built
            was_updated = outcome is not None and outcome.value == "updated"
            bridge.onStatusChanged("正在构建图像数据索引，可能需要若干分钟")
            ensure_all_image_dbs_built(status_cb=bridge.onStatusChanged, force=was_updated)
        except BaseException:
            logger.exception("Image db rebuild failed; continuing.")
    else:
        logger.info("Game data integrity OK, fast startup.")

    # ── Step 2: 还原已保存 tabs ─────────────────────────────────
    try:
        bridge.onStatusChanged("正在启动…")
        shared = store.read_shared()
        names = [n for n in (shared.profiles.open_tabs or []) if n in set(store.list())]
        tab_manager.restore(names, shared.profiles.last_used)
    except Exception:
        logger.exception("Tab restoration failed; continuing.")

    # ── Step 3: 启动全局热键 ─────────────────────────────────────
    try:
        hotkey_mgr.start()
    except Exception:
        logger.exception("Failed to start hotkeys")

    # ── Step 4: 检查迁移和更新日志 ─────────────────────────────
    # 外壳没有 Splash 对话框，这两个信号改由外壳的 Notice/Modal 承担，
    # 此处保留桥上的信号发射，无人监听时为无操作。
    bridge._check_and_show_migration()
    bridge._check_and_show_changelog()

    # ── UI 就绪：隐藏 Splash，显示主界面 ─────────────────────
    bridge._set_ready(True)

    # ── Step 5: 启动后台检查（仅数据完整时） ─────────────────
    if not needs_blocking:
        game_data_ctrl.startBackgroundCheck()


# ── Entry point ────────────────────────────────────────────────────


def apply_color_scheme(app: QApplication, color_scheme: str) -> None:
    """把配色偏好写进 Qt 的样式提示。

    :param app: 应用实例。
    :param color_scheme: ``auto``/``light``/``dark``。
    """
    if color_scheme not in ('auto', 'light', 'dark'):
        return
    style_hints = app.styleHints()
    unset_color_scheme = getattr(style_hints, 'unsetColorScheme', None)
    set_color_scheme = getattr(style_hints, 'setColorScheme', None)
    if not callable(set_color_scheme) and not callable(unset_color_scheme):
        return
    if color_scheme == 'auto':
        if callable(unset_color_scheme):
            unset_color_scheme()
        elif callable(set_color_scheme):
            set_color_scheme(Qt.ColorScheme.Unknown)
    elif color_scheme == 'light':
        if callable(set_color_scheme):
            set_color_scheme(Qt.ColorScheme.Light)
    else:
        if callable(set_color_scheme):
            set_color_scheme(Qt.ColorScheme.Dark)


def apply_theme_color(app: QApplication, color_value: str | None) -> None:
    """把主题色写进调色板的强调色。

    :param app: 应用实例。
    :param color_value: 颜色字符串，空值忽略。
    """
    if not color_value:
        return
    color = QColor(color_value)
    if not color.isValid():
        return
    palette = app.palette()
    palette.setColor(QPalette.ColorRole.Highlight, color)
    accent_role = getattr(QPalette.ColorRole, 'Accent', None)
    if accent_role is not None:
        palette.setColor(accent_role, color)
    app.setPalette(palette)


def _install_sigint_handler(app: QApplication) -> None:
    """把 Windows 上的 Ctrl+C 转成正常的 Qt 退出请求。

    :param app: 应用实例。
    """
    if sys.platform != "win32":
        return

    def _handle_sigint(_signum: int, _frame: object) -> None:
        logger.info("SIGINT received; requesting Qt event loop shutdown.")
        app.quit()

    signal.signal(signal.SIGINT, _handle_sigint)


def _active_run(tabs):
    """取当前激活 tab 的运行控制器。

    :param tabs: 外壳的 tab 注册表。
    :returns: 运行控制器，无激活 tab 时为 None。
    """
    index = tabs.activeTabIndex
    if index is None or index < 0:
        return None
    return tabs.runCtrlAt(index)


def _hotkey_stop(tabs) -> None:
    run = _active_run(tabs)
    if run is not None:
        run.stop()


def _hotkey_get_pause(tabs) -> bool | None:
    run = _active_run(tabs)
    if run is None:
        return None
    return run.is_paused


def _hotkey_pause(tabs) -> None:
    run = _active_run(tabs)
    if run is not None:
        run.pause()


def _hotkey_resume(tabs) -> None:
    run = _active_run(tabs)
    if run is not None:
        run.resume()


def _app_font() -> QFont:
    """按平台选择界面字体。

    :returns: 应用的默认字体。
    """
    if sys.platform == 'win32':
        return QFont("Microsoft YaHei UI", 9)
    if sys.platform == 'darwin':
        return QFont("PingFang SC", 13)
    return QFont("Noto Sans CJK SC", 10)


def build_shell(store):
    """装配 kaa 的外壳会话，供入口与自检共用。

    :param store: 配置 store。
    :returns:（外壳, 后台启动阶段用的运行状态字典）。
    """
    from kotonebot.app.ui import Shell
    from kaa.application.ui.shell.manifest import build_manifest

    extras: dict[str, object] = {}
    shell = Shell(build_manifest(store, extra_contexts=extras))
    tabs = shell.tabs

    notice = NoticeBackend()
    game_data_ctrl = GameDataUpdateController(store, notice=notice)
    bridge = _SplashBridge(store)
    hotkey_mgr = HotkeyManager(
        request_stop=lambda: _hotkey_stop(tabs),
        get_pause_status=lambda: _hotkey_get_pause(tabs),
        request_pause=lambda: _hotkey_pause(tabs),
        request_resume=lambda: _hotkey_resume(tabs),
    )

    extras.update({
        'GameDataCtrl': game_data_ctrl,
        'TelemetryConsentController': TelemetryConsentController(store),
        'PreferencesController': PreferencesController(store),
        'ProfileStore': ProfileStoreBackend(tabs, store),
        'splash': bridge,
        'AppThemeController': AppThemeController(store),
        'ScheduleController': ScheduleController(store),
    })

    bridge.showChangelogDialog.connect(
        lambda title, content: shell.modal.show(
            title,
            content,
            [{'text': shell.texts.resolve('ui.ok'), 'value': 'ok'}],
        )
    )
    bridge.showMigrationDialog.connect(
        lambda names: shell.notice.show('配置已迁移：' + '、'.join(str(n) for n in names))
    )
    return shell, {'bridge': bridge, 'hotkeys': hotkey_mgr, 'game_data': game_data_ctrl}


def main() -> None:
    """启动 kotonebot 外壳，装载 kaa 的页面与控制器。"""
    QQuickStyle.setStyle("FluentWinUI3")

    app = QApplication(sys.argv)
    app.setApplicationName("琴音小助手")
    app.setWindowIcon(QIcon(str(_ICON_PATH)))
    _install_sigint_handler(app)
    app.setFont(_app_font())

    store = create_store()
    shared = store.read_shared()
    apply_color_scheme(app, shared.interface.color_scheme)
    apply_theme_color(app, shared.interface.theme_color)

    from kotonebot.app.ui.contracts.manifest import BootStage

    shell, runtime = build_shell(store)
    hotkey_mgr = runtime['hotkeys']
    bridge = runtime['bridge']
    game_data_ctrl = runtime['game_data']

    shell.add_boot_stage(BootStage(
        key='正在启动…',
        run=lambda: _startup_task(bridge, store, shell.tabs, hotkey_mgr, game_data_ctrl),
    ))

    logger.info("Starting Qt event loop (kotonebot shell mode).")

    try:
        exit_code = shell.run()
    finally:
        hotkey_mgr.stop()
    logger.info("Qt event loop exited with code %s.", exit_code)
