"""任务服务：持有运行句柄并向 UI / CLI 转发运行状态。"""

import logging
from collections.abc import Iterable

from kotonebot.app import RunHandle, RunOutcome, TaskSpec

from kaa.main.kaa import Kaa
from kaa.tasks import TASK_CATALOG

logger = logging.getLogger(__name__)


class TaskService:
    """管理运行句柄，向 UI / CLI 提供状态查询与控制。"""

    def __init__(self, kaa_instance: Kaa):
        self._kaa = kaa_instance
        self._handle: RunHandle | None = None
        self.is_stopping: bool = False
        self._task_status: dict[TaskSpec, str] = {
            spec: 'pending' for spec in TASK_CATALOG.all()
        }

        def _on_stopped(reason: str, exception: Exception | None) -> None:
            self.is_stopping = False
            for task in self._task_status:
                if self._task_status[task] == 'running':
                    self._task_status[task] = 'pending'

        def _on_task_status_changed(task: TaskSpec, status: str) -> None:
            self._task_status[task] = status

        kaa_instance.events.stopped += _on_stopped
        kaa_instance.events.task_status_changed += _on_task_status_changed

    def is_running(self) -> bool:
        """是否有任务正在运行。"""
        return self._handle is not None and self._handle.is_running

    def attach_handle(self, handle: RunHandle) -> None:
        """接管外部调度器创建的运行句柄，使 UI 状态持续可见。"""
        self._handle = handle
        self.is_stopping = False

    def _start(self, tasks: Iterable[TaskSpec]) -> RunHandle:
        """启动一次运行并返回句柄。"""
        if self.is_running():
            logger.warning('Cannot start tasks, a task is already running.')
            raise RuntimeError('A task is already running.')
        handle = self._kaa.start(tasks)
        self._handle = handle
        self.is_stopping = False
        return handle

    def _start_all(self) -> RunHandle:
        """启动全部启用任务并返回句柄。

        任务解析在 ``Kaa.start_all`` 内部基于配置快照进行，保证与任务
        执行使用同一份配置。
        """
        if self.is_running():
            logger.warning('Cannot start tasks, a task is already running.')
            raise RuntimeError('A task is already running.')
        handle = self._kaa.start_all()
        self._handle = handle
        self.is_stopping = False
        return handle

    def start_all_tasks(self) -> None:
        """启动全部启用任务。"""
        logger.info('Starting all tasks...')
        self._start_all()

    def start_single_task(self, task_id: str) -> None:
        """按 id 单独启动一个任务。

        :param task_id: 任务 id。
        :raises TaskNotFoundError: id 不存在时抛出。
        """
        spec = TASK_CATALOG.get(task_id)
        logger.info('Starting single task: %s', spec.id)
        self._start((spec,))

    @staticmethod
    def _wait(handle: RunHandle) -> RunOutcome:
        """等待运行结束。主线程收到 Ctrl+C 时转调中断，再等待终态。"""
        try:
            return handle.wait()
        except KeyboardInterrupt:
            logger.info('Keyboard interrupt received, stopping tasks...')
            handle.interrupt()
            return handle.wait()

    def run_all_blocking(self) -> RunOutcome:
        """阻塞运行全部启用任务，供 CLI 使用。"""
        handle = self._start_all()
        return self._wait(handle)

    def run_tasks_blocking(self, tasks: Iterable[TaskSpec]) -> RunOutcome:
        """阻塞运行指定任务，供 CLI 使用。"""
        task_list = tuple(tasks)
        if not task_list:
            raise RuntimeError('Cannot run tasks blocking: task list is empty.')
        logger.info('Starting %d task(s)...', len(task_list))
        return self._wait(self._start(task_list))

    def run_single_blocking(self, task_id: str) -> RunOutcome:
        """按 id 阻塞运行单个任务，供 CLI 使用。"""
        return self._wait(self._start((TASK_CATALOG.get(task_id),)))

    def stop_tasks(self) -> None:
        """请求中断当前运行。"""
        if not self.is_running() or self.is_stopping:
            logger.warning('No tasks are running or tasks are already stopping.')
            return
        logger.info('Stopping tasks...')
        self.is_stopping = True
        if self._handle is not None:
            self._handle.interrupt()

    def get_task_statuses(self) -> list[tuple[str, str]]:
        """返回所有任务的展示名与状态。"""
        return [(task.name, status) for task, status in self._task_status.items()]

    def toggle_pause(self) -> bool | None:
        """切换暂停 / 恢复，返回切换后的暂停状态。"""
        if self._handle is None or not self._handle.is_running:
            logger.warning('Cannot toggle pause, no active task.')
            return None
        if self._handle.is_paused:
            self._handle.resume()
            logger.info('Tasks resumed.')
            return False
        self._handle.pause()
        logger.info('Tasks paused.')
        return True

    def get_pause_status(self) -> bool | None:
        """当前是否暂停，无运行时返回 None。"""
        if self._handle is None:
            return None
        return self._handle.is_paused

    def request_pause(self) -> None:
        """请求暂停，可在任意线程调用。"""
        if self._handle is not None:
            self._handle.pause()

    def request_resume(self) -> None:
        """请求恢复，可在任意线程调用。"""
        if self._handle is not None:
            self._handle.resume()

    def get_all_tasks(self) -> list[dict[str, str]]:
        """返回所有已注册任务的 id 与展示名，供 UI 列表使用。

        UI 用 ``id`` 发起单跑，用 ``name`` 渲染文案；id 是唯一索引键。
        """
        return [{'id': spec.id, 'name': spec.name} for spec in TASK_CATALOG.all()]
