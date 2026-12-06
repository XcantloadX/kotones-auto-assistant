import sys
from PySide6.QtCore import QObject, Property, Signal, Slot

from kotonebot.app.profile import ProfileStore

from kaa.application.ui.platform_win32 import resolve_window_style
from kaa.config.schema import KaaConfig
from kaa.config.shared import KaaSharedSettings


class AppThemeController(QObject):
    windowStyleChanged = Signal()

    def __init__(
        self,
        store: ProfileStore[KaaConfig, KaaSharedSettings],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = store

    def _get_window_style(self) -> str:
        style = self._store.read_shared().interface.window_style
        if sys.platform != 'win32':
            return 'solid'
        if style in ('mica', 'acrylic', 'blur', 'solid'):
            return style
        if sys.getwindowsversion().build >= 22000:
            return 'mica'
        return 'solid'

    windowStyle = Property(str, _get_window_style, notify=windowStyleChanged)

    @Slot()
    def refreshWindowStyle(self) -> None:
        self.windowStyleChanged.emit()
