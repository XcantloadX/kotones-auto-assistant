"""kaa 的界面清单。"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Callable

from kotonebot.app.ui import (
    BootStage,
    ShellManifest,
    ShellPage,
    ShellTab,
    SettingsSection,
    TextResolver,
)
from kotonebot.app.ui.i18n import DEFAULTS
from kotonebot.app.ui.shell import QML_DIR as _SHELL_QML_DIR

from .adapters import KaaAppearance, KaaConfigAdapter, KaaScheduleStore, KaaScheduleTarget, KaaTaskSource
from .session import KaaShellSession

if TYPE_CHECKING:
    from kotonebot.app.profile import ProfileStore

    from kaa.config.schema import KaaConfig
    from kaa.config.shared import KaaSharedSettings

QML_DIR = _SHELL_QML_DIR
"""外壳 QML 目录:外壳独占页面位于 KotonebotUi 模块内。"""

APP_QML_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'qml')
"""kaa 自有 QML 目录:业务页面、设置分节、应用对话框。"""

APP_PAGES_DIR = os.path.join(APP_QML_DIR, 'pages')
"""业务页面目录。"""

PAGES_DIR = os.path.join(QML_DIR, 'KotonebotUi', 'Pages')
"""外壳独占页面目录。"""

ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'icon.png')
"""窗口图标。"""

PAGES = (
    ShellPage(
        key='overview', title_key='nav.overview',
        source=os.path.join(APP_PAGES_DIR, 'OverviewPage.qml'),
        props=('configManagerDialog', 'scheduleManagerDialog'),
    ),
    ShellPage(
        key='control', title_key='nav.control',
        source=os.path.join(APP_PAGES_DIR, 'ControlPage.qml'),
        props=('runCtrl', 'progressCtrl', 'feedbackCtrl', 'keepScreenshots'),
    ),
    ShellPage(
        key='tasks', title_key='nav.tasks',
        source=os.path.join(PAGES_DIR, 'TaskPage.qml'),
        props=('runCtrl',),
    ),
    ShellPage(
        key='settings', title_key='nav.settings',
        source=os.path.join(APP_PAGES_DIR, 'SettingsPage.qml'),
        props=('settingsCtrl', 'runCtrl'),
    ),
    ShellPage(
        key='scheme', title_key='nav.scheme',
        source=os.path.join(APP_PAGES_DIR, 'ProducePage.qml'),
        props=('produceCtrl',),
    ),
    ShellPage(
        key='update', title_key='nav.update',
        source=os.path.join(APP_PAGES_DIR, 'UpdatePage.qml'),
        props=('updateCtrl',),
    ),
    ShellPage(
        key='logs', title_key='nav.logs',
        source=os.path.join(PAGES_DIR, 'LogPage.qml'),
        props=('logBridge',),
    ),
    ShellPage(
        key='about', title_key='nav.about',
        source=os.path.join(PAGES_DIR, 'AboutPage.qml'),
    ),
    ShellPage(
        key='preferences', title_key='nav.preferences',
        source=os.path.join(PAGES_DIR, 'PreferencesPage.qml'),
        props=('prefsCtrl',),
    ),
)
"""应用的全部页面。"""

TABS = (
    ShellTab(
        key='overview', title_key='nav.overview', icon='home_20_regular',
        pages=('overview',), pinned=True,
    ),
    ShellTab(
        key='profile', icon='xbox_controller_20_regular',
        pages=('control', 'tasks', 'settings', 'scheme', 'update', 'logs', 'about'),
        per_profile=True,
    ),
    ShellTab(
        key='preferences', title_key='nav.preferences', icon='settings_20_regular',
        pages=('preferences',),
    ),
)
"""tab 栏的声明：总览固定页、profile tab 模板、偏好 tab。"""

SETTINGS_SECTIONS = (
    SettingsSection(
        key='daily', title_key='nav.settings',
        source=os.path.join(APP_PAGES_DIR, 'sections', 'DailySection.qml'),
    ),
    SettingsSection(
        key='emulator', title_key='nav.settings',
        source=os.path.join(APP_PAGES_DIR, 'sections', 'EmulatorSection.qml'),
    ),
    SettingsSection(
        key='misc', title_key='nav.settings',
        source=os.path.join(APP_PAGES_DIR, 'sections', 'MiscSection.qml'),
    ),
)
"""设置页的应用分节。"""

OVERLAY = {
    'zh_CN': {
        'kaa.name': '琴音小助手',
        'kaa.title': '琴音小助手',
    },
}
"""kaa 的文案覆盖。"""


def build_manifest(
    store: 'ProfileStore[KaaConfig, KaaSharedSettings]',
    *,
    boot_stages: tuple[BootStage, ...] = (),
    profile_getter: Callable[[], str] | None = None,
    parent: object | None = None,
    schedule_target: KaaScheduleTarget | None = None,
    extra_contexts: 'dict[str, object] | None' = None,
) -> ShellManifest:
    """构造 kaa 的界面清单。

    :param store: 配置 store。
    :param boot_stages: 启动阶段，由入口提供。
    :param profile_getter: 当前 profile 名称，默认取共享偏好的 ``last_used``。
    :param parent: 控制器挂靠的父对象。
    :param schedule_target: 定时执行落点，入口建好 tab 编排后注入。
    :param extra_contexts: 额外 QML 全局对象，由入口填充。
    :returns: 界面清单。
    """
    shared = store.read_shared()
    if profile_getter is None:
        profile_getter = lambda: shared.profiles.last_used or ''  # noqa: E731
    appearance = KaaAppearance(store)
    texts = TextResolver(DEFAULTS, OVERLAY, language=appearance.language())
    target = schedule_target or KaaScheduleTarget()

    def sessions(profile_name: str) -> KaaShellSession:
        return KaaShellSession(profile_name, store, parent)

    manifest = ShellManifest(
        app_id='kaa',
        app_name_key='kaa.name',
        title_key='kaa.title',
        icon_path=ICON_PATH,
        qml_root=APP_QML_DIR,
        sessions=sessions,
        profiles=KaaConfigAdapter(store),
        appearance=appearance,
        texts=texts,
        tasks=KaaTaskSource(store, profile_getter),
        pages=PAGES,
        tabs=TABS,
        settings_sections=SETTINGS_SECTIONS,
        schedule_store=KaaScheduleStore(store),
        schedule_target=target,
        boot_stages=boot_stages,
        splash_source=os.path.join(APP_QML_DIR, 'splash', 'KaaSplash.qml'),
        tick_interval_ms=30_000,
        languages=('zh_CN', 'en_US'),
        extra_contexts=extra_contexts if extra_contexts is not None else {},
    )
    return manifest
