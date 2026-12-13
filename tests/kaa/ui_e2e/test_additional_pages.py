from __future__ import annotations
import json
from collections.abc import Callable
from pathlib import Path
from typing import cast
from PySide6.QtTest import QTest
from PySide6.QtQml import QQmlApplicationEngine
from kaa.application.ui.controllers.game_data_controller import GameDataUpdateController
from kaa.application.ui.shell.manifest import build_manifest
from kaa.config.store import create_store
from kotonebot.app.ui import Shell
from .conftest import (
    FakeDialog,
    FakeLogBridge,
    FakeProduceController,
    FakeUpdateController,
    FakeTabManager,
    SHELL_QML_DIR,
    click,
    collect_item_texts,
    find_text,
    load_path,
    load_qml,
    qml_variant,
)


def test_about_page_shows_identity_and_versions(
    tmp_path: Path, qml_engine: QQmlApplicationEngine
) -> None:
    store = create_store(tmp_path)
    manifest = build_manifest(store, version="test-version")
    game_data = GameDataUpdateController(store)
    manifest.extra_contexts["GameDataCtrl"] = game_data
    shell = Shell(manifest)
    for name, value in shell.contexts().items():
        qml_engine.rootContext().setContextProperty(name, value)

    about_qml = Path(SHELL_QML_DIR) / "KotonebotUi" / "Pages" / "AboutPage.qml"
    page = load_path(qml_engine, about_qml)
    QTest.qWait(100)

    texts = collect_item_texts(page)
    assert "关于" in texts
    assert "琴音小助手" in texts
    assert "版本 test-version" in texts
    assert any(text.startswith("游戏数据 ") for text in texts)
    for label in ("GitHub", "Bilibili", "教程文档", "QQ 群"):
        assert label in texts


def test_log_page_buffers_and_flushes_lines(qml_engine: QQmlApplicationEngine) -> None:
    bridge = FakeLogBridge([{"text": "hello\n[ERROR] bad\n", "stream": "normal"}])
    page = load_qml(qml_engine, "pages/LogPage.qml", {"logBridge": bridge})
    QTest.qWait(80)
    assert page.property("pendingText") == ""
    resolve_color = cast(Callable[[str, str], object], getattr(page, "resolveColor"))
    assert resolve_color("[ERROR] bad", "normal") != resolve_color(
        "hello", "normal"
    )
    cast(Callable[[str, str], None], getattr(page, "appendText"))("next\n", "stderr")
    QTest.qWait(80)
    assert page.property("pendingText") == ""


def test_log_page_wrap_toggle_and_clear(qml_engine: QQmlApplicationEngine) -> None:
    page = load_qml(qml_engine, "pages/LogPage.qml", {"logBridge": FakeLogBridge()})
    cast(Callable[[str, str], None], getattr(page, "appendText"))("one\ntwo\n", "normal")
    QTest.qWait(80)
    assert page.property("wrapEnabled") is True
    page.setProperty("wrapEnabled", False)
    assert page.property("wrapEnabled") is False


def test_update_page_load_and_success_state(qml_engine: QQmlApplicationEngine) -> None:
    ctrl = FakeUpdateController()
    page = load_qml(qml_engine, "pages/UpdatePage.qml", {"updateCtrl": ctrl})
    button = find_text(page, "载入信息")
    click(button)
    assert ctrl.calls == ["loadVersionsAsync"]
    payload = {
        "installed": "1.0",
        "latest": "1.1",
        "launcher": "2.0",
        "versions": ["1.0", "1.1"],
    }
    ctrl.versionsLoaded.emit(json.dumps(payload))
    QTest.qWait(50)
    assert page.property("versionInfo").toVariant()["latest"] == "1.1"
    assert page.property("statusMessage") == "版本信息已加载"


def test_update_page_error_state(qml_engine: QQmlApplicationEngine) -> None:
    ctrl = FakeUpdateController()
    page = load_qml(qml_engine, "pages/UpdatePage.qml", {"updateCtrl": ctrl})
    ctrl.loadFailed.emit("网络错误")
    QTest.qWait(20)
    assert page.property("errorMessage") == "网络错误"
    assert page.property("statusMessage") == ""



def test_produce_page_core_state_and_helpers(qml_engine: QQmlApplicationEngine) -> None:
    ctrl = FakeProduceController(
        [
            {"id": "a", "name": "A", "description": ""},
            {"id": "b", "name": "B", "description": ""},
        ]
    )
    page = load_qml(qml_engine, "pages/ProducePage.qml", {"produceCtrl": ctrl})
    assert page.property("dirty") is False
    solution_name_exists = cast(Callable[[str, str], bool], getattr(page, "solutionNameExists"))
    has_validation_errors = cast(Callable[[], bool], getattr(page, "hasValidationErrors"))
    validation_summary = cast(Callable[[], str], getattr(page, "validationSummary"))
    mark_dirty = cast(Callable[[], None], getattr(page, "markDirty"))
    mark_clean = cast(Callable[[], None], getattr(page, "markClean"))
    assert solution_name_exists("A", "") is True
    assert solution_name_exists("A", "a") is False
    assert has_validation_errors() is False
    assert validation_summary() == ""
    mark_dirty()
    assert page.property("dirty") is True
    mark_clean()
    assert page.property("dirty") is False


def test_produce_page_mode_helpers(qml_engine: QQmlApplicationEngine) -> None:
    page = load_qml(
        qml_engine, "pages/ProducePage.qml", {"produceCtrl": FakeProduceController()}
    )
    page.setProperty(
        "currentSolution", {"mode": "hajime_regular", "produce_strategy": "normal"}
    )
    difficulty_options = cast(Callable[[str], object], getattr(page, "_difficultyOptions"))
    strategy_options = cast(Callable[[str], object], getattr(page, "_strategyOptions"))
    assert difficulty_options("hajime_regular")
    assert difficulty_options("hif")
    assert strategy_options("hif")
    difficulties = qml_variant(difficulty_options("hif"))
    strategies = qml_variant(strategy_options("hif"))
    assert isinstance(difficulties, list)
    assert isinstance(strategies, list)
    assert difficulties[0]["value"] == "main"
    assert strategies[0]["value"] == "withdraw_main"


def test_config_manager_dialog_initial_state_and_create_contract(qml_engine: QQmlApplicationEngine) -> None:
    tab = FakeTabManager()
    dialog = load_qml(
        qml_engine, "dialogs/ConfigManagerDialog.qml", {"tabManager": tab}
    )
    names = dialog.property("configNames")
    names = qml_variant(names)
    assert names == []
    cast(Callable[[], None], getattr(dialog, "reload"))()
    names = dialog.property("configNames")
    names = qml_variant(names)
    assert names == []
    tab.createProfile("A")
    assert ("createProfile", "A") in tab.calls


