"""任务服务结局转发：RunOutcome / raise_if_failed / wait。"""

import dataclasses
import types
from typing import cast

import pytest

from kotonebot.app import RunOutcome, TaskSpec
from kotonebot.errors import TaskNotFoundError
from kaa.application.services.task_service import TaskService
from kaa.main.kaa import Kaa


class _FakeEvent:
    def __init__(self) -> None:
        self.handlers: list = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def __isub__(self, handler):
        if handler in self.handlers:
            self.handlers.remove(handler)
        return self


class _FakeHandle:
    """最小运行句柄替身。"""

    def __init__(self, outcome: RunOutcome, interrupt_on_wait: bool = False) -> None:
        self.outcome = outcome
        self.interrupt_on_wait = interrupt_on_wait
        self.interrupted = False
        self.is_running = True
        self.is_paused = False

    def interrupt(self) -> None:
        self.interrupted = True
        self.is_running = False

    def pause(self) -> None:
        self.is_paused = True

    def resume(self) -> None:
        self.is_paused = False

    def wait(self, timeout: float | None = None) -> RunOutcome:
        if self.interrupt_on_wait and not self.interrupted:
            raise KeyboardInterrupt()
        self.is_running = False
        return self.outcome


def _make_service(handle: _FakeHandle | None = None) -> tuple[TaskService, types.SimpleNamespace]:
    kaa = types.SimpleNamespace(
        events=types.SimpleNamespace(stopped=_FakeEvent(), task_status_changed=_FakeEvent()),
        config=types.SimpleNamespace(tasks=types.SimpleNamespace()),
        catalog=types.SimpleNamespace(resolve=lambda config: ()),
        start=lambda tasks: handle,
    )
    return TaskService(cast(Kaa, kaa)), kaa


# ── 结局语义 ──────────────────────────────────────────────────────

class TestOutcome:
    def test_completed_silent(self):
        RunOutcome(reason='completed', results=(), exception=None).raise_if_failed()

    def test_user_request_silent(self):
        RunOutcome(reason='user_request', results=(), exception=None).raise_if_failed()

    def test_error_reraises_same_object(self):
        exc = ValueError('boom')
        outcome = RunOutcome(reason='error', results=(), exception=exc)
        with pytest.raises(ValueError) as exc_info:
            outcome.raise_if_failed()
        assert exc_info.value is exc

    def test_error_without_exception_silent(self):
        RunOutcome(reason='error', results=(), exception=None).raise_if_failed()

    def test_frozen(self):
        outcome = RunOutcome(reason='completed', results=(), exception=None)
        with pytest.raises(dataclasses.FrozenInstanceError):
            outcome.reason = 'error'  # type: ignore[misc]


# ── 等待与句柄 ────────────────────────────────────────────────────

class TestWait:
    def test_returns_outcome_snapshot(self):
        outcome = RunOutcome(reason='completed', results=(), exception=None)
        handle = _FakeHandle(outcome)
        assert TaskService._wait(handle) is outcome

    def test_keyboard_interrupt_requests_stop(self):
        outcome = RunOutcome(reason='user_request', results=(), exception=None)
        handle = _FakeHandle(outcome, interrupt_on_wait=True)
        assert TaskService._wait(handle) is outcome
        assert handle.interrupted

    def test_attach_handle_updates_running(self):
        handle = _FakeHandle(RunOutcome(reason='completed', results=(), exception=None))
        ts, _ = _make_service(handle)
        assert not ts.is_running()
        ts.attach_handle(handle)
        assert ts.is_running()

    def test_start_all_attaches_handle(self):
        handle = _FakeHandle(RunOutcome(reason='completed', results=(), exception=None))
        ts, kaa = _make_service(handle)
        specs = (TaskSpec('a', 'A', '', lambda: None),)
        kaa.catalog.resolve = lambda config: specs
        ts.start_all_tasks()
        assert ts.is_running()

    def test_get_all_tasks_carries_id_and_name(self):
        ts, _ = _make_service()
        items = ts.get_all_tasks()
        assert {'id': 'clear_logs', 'name': '清理日志'} in items


# ── 单任务入参解析 ────────────────────────────────────────────────

class TestStartSingleTask:
    """单跑入参只认 id；展示名不再参与解析。"""

    def test_resolves_by_id(self):
        handle = _FakeHandle(RunOutcome(reason='completed', results=(), exception=None))
        ts, kaa = _make_service(handle)
        started: list = []
        kaa.start = lambda tasks: started.append(tasks) or handle
        ts.start_single_task('start_game')
        assert [spec.id for spec in started[0]] == ['start_game']

    def test_display_name_is_not_accepted(self):
        ts, _ = _make_service()
        with pytest.raises(TaskNotFoundError):
            ts.start_single_task('启动游戏')

    def test_unknown_raises(self):
        ts, _ = _make_service()
        with pytest.raises(TaskNotFoundError):
            ts.start_single_task('不存在的任务')
