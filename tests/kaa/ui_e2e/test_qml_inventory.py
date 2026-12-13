from __future__ import annotations
from pathlib import Path
from PySide6.QtQml import QQmlApplicationEngine
import pytest
from .conftest import (
    FakeDialog,
    FakeRunController,
    load_path,
    QML_DIR,
    SHELL_QML_DIR,
    APP_QML_DIR,
)


MOD_DIR = Path(SHELL_QML_DIR) / "KotonebotUi"
SHELL_QML = Path(SHELL_QML_DIR)
KAA_QML = Path(APP_QML_DIR)

# 外壳独占的单源组件：仅在 KotonebotUi 模块内存在。
MOD_PATHS = [
    "AppTheme.qml",
    "FluentIcons.qml",
    "FluentIcon.qml",
    "HelpTip.qml",
    "Link.qml",
    "PageContainer.qml",
    "PageHeader.qml",
    "Components/FormField.qml",
    "Components/InstancePicker.qml",
    "Components/MultiSelect.qml",
    "Components/SegmentedButton.qml",
    "Components/Select.qml",
    "Components/FieldRegistrar.qml",
    "Components/FormBinder.qml",
    "Components/FormCheckBox.qml",
    "Components/FormComboBox.qml",
    "Components/FormError.qml",
    "Components/FormGroupBox.qml",
    "Components/FormInstancePicker.qml",
    "Components/FormNotice.qml",
    "Components/FormSection.qml",
    "Components/FormSegmentedButton.qml",
    "Components/FormSpinBox.qml",
    "Components/FormTextField.qml",
    "Components/HotkeyField.qml",
    "Dialogs/ScheduleManagerDialog.qml",
    "Pages/AboutPage.qml",
    "Pages/LogPage.qml",
    "Pages/PreferencesPage.qml",
    "Pages/TaskPage.qml",
]

# 应用自有 QML：页面体、设置分节与应用专属对话框留在 kaa。
APP_PATHS = [
    "components/IdolPickerDialog.qml",
    "dialogs/ExportReportDialog.qml",
    "dialogs/ReportExportResultDialog.qml",
    "pages/ControlPage.qml",
    "pages/OverviewPage.qml",
    "pages/ProducePage.qml",
    "pages/SettingsPage.qml",
    "pages/UpdatePage.qml",
    "pages/sections/DailySection.qml",
    "pages/sections/EmulatorSection.qml",
    "pages/sections/MiscSection.qml",
    "pages/sections/ProduceSection.qml",
    "pages/sections/UpdatePrefsSection.qml",
    "pages/sections/GameDataPrefsSection.qml",
]


def _props(path: str) -> dict[str, object]:
    name = Path(path).name
    if name == "FluentIcon.qml":
        return {"glyph": "\uf001"}
    if name == "OverviewPage.qml":
        return {"configManagerDialog": FakeDialog(), "scheduleManagerDialog": FakeDialog()}
    if name in ("ControlPage.qml", "TaskPage.qml"):
        return {"runCtrl": FakeRunController()}
    if name == "SettingsPage.qml":
        return {
            "settingsCtrl": __import__(
                "tests.kaa.ui_e2e.conftest", fromlist=["FakeSettingsController"]
            ).FakeSettingsController()
        }
    if name == "PreferencesPage.qml":
        return {
            "prefsCtrl": __import__(
                "tests.kaa.ui_e2e.conftest", fromlist=["FakePrefsController"]
            ).FakePrefsController()
        }
    if name == "ProducePage.qml":
        return {
            "produceCtrl": __import__(
                "tests.kaa.ui_e2e.conftest", fromlist=["FakeProduceController"]
            ).FakeProduceController()
        }
    if name == "LogPage.qml":
        return {
            "logBridge": __import__(
                "tests.kaa.ui_e2e.conftest", fromlist=["FakeLogBridge"]
            ).FakeLogBridge()
        }
    if name == "UpdatePage.qml":
        return {
            "updateCtrl": __import__(
                "tests.kaa.ui_e2e.conftest", fromlist=["FakeUpdateController"]
            ).FakeUpdateController()
        }
    if name == "HotkeyField.qml":
        return {"label": "Test"}
    return {}


def test_app_theme_resolves_controller_from_qml_singleton_scope(qml_engine: QQmlApplicationEngine) -> None:
    root = load_path(qml_engine, MOD_DIR / "AppTheme.qml")
    assert bool(root.property("isSolid")) is True


@pytest.mark.parametrize("path", MOD_PATHS)
def test_every_module_component_can_be_instantiated(qml_engine: QQmlApplicationEngine, path: str) -> None:
    root = load_path(qml_engine, MOD_DIR / path, _props(path))
    assert root is not None


@pytest.mark.parametrize("path", APP_PATHS)
def test_every_app_component_can_be_instantiated(qml_engine: QQmlApplicationEngine, path: str) -> None:
    root = load_path(qml_engine, KAA_QML / path, _props(path))
    assert root is not None


def test_shell_owns_only_app_agnostic_pages() -> None:
    """外壳页面不得引用应用全局对象（R-A）。"""
    forbidden = ("ScheduleController", "TabManager.allConfigsJson", "settingsCtrl")
    for qml in (MOD_DIR / "Pages").rglob("*.qml"):
        text = qml.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{qml.name} 引用了 {token}"


def test_no_page_is_duplicated_between_shell_and_app() -> None:
    """页面与组件只有一份：外壳独占的在模块内，业务页面在 kaa 内。"""
    module_names = {p.name for p in MOD_DIR.rglob("*.qml")}
    app_names = {p.name for p in KAA_QML.rglob("*.qml")}
    assert not (module_names & app_names)
    assert not (module_names & {p.name for p in SHELL_QML.glob("*.qml")})
    assert (KAA_QML / "pages" / "SettingsPage.qml").exists()
    assert (MOD_DIR / "Pages" / "TaskPage.qml").exists()
