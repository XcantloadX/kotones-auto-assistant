from __future__ import annotations

from PySide6.QtCore import QUrl
from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent

from kaa.config.store import create_store
from kaa.main.qml_app import build_shell
from kotonebot.app.ui.shell import QML_DIR as SHELL_QML_DIR


def test_shell_main_qml_compiles_with_kaa_manifest(qml_engine: QQmlApplicationEngine) -> None:
    """外壳 QML 在 kaa 清单下必须无错编译。"""
    shell, _runtime = build_shell(create_store())
    for name, value in shell.contexts().items():
        qml_engine.rootContext().setContextProperty(name, value)

    qml_engine.addImportPath(SHELL_QML_DIR)
    component = QQmlComponent(qml_engine, QUrl.fromLocalFile(str(SHELL_QML_DIR + "/main.qml")))
    assert component.status() == QQmlComponent.Status.Ready, "\n".join(
        e.toString() for e in component.errors()
    )


def test_manifest_exposes_kaa_pages_and_sections(qml_engine: QQmlApplicationEngine) -> None:
    shell, _runtime = build_shell(create_store())
    pages = shell.pages
    assert [p["key"] for p in pages] == [
        "overview", "control", "tasks", "settings", "scheme", "update", "logs", "about",
        "preferences"
    ]
    for page in pages:
        assert page["source"].startswith("file:///")
    sections = shell.settingsSections
    assert [s["key"] for s in sections] == ["daily", "emulator", "misc"]


def test_manifest_points_splash_at_kaa_own_overlay(qml_engine: QQmlApplicationEngine) -> None:
    """启动画面用 kaa 自己的版本（图标 + 版本号 + 数据下载进度），不落回外壳通用画面。"""
    shell, _runtime = build_shell(create_store())
    source = shell.splashSource
    assert source.startswith("file:///")
    assert source.endswith("splash/KaaSplash.qml")
    path = source[len("file:///"):]
    from pathlib import Path
    assert Path(path).exists(), path

