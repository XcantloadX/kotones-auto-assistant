"""kaa 应用内的运行事件。由 runner 钩子驱动，不依赖核心运行实体。"""

from typing import Generic, ParamSpec, TypeVar

from kotonebot.app import TaskSpec

P = ParamSpec('P')
R = TypeVar('R')


class Event(Generic[P, R]):
    """线程安全的监听器集合。"""

    def __init__(self) -> None:
        self.__listeners: list = []

    def add_listener(self, func) -> None:
        """注册监听器，重复注册只保留一份。"""
        if func not in self.__listeners:
            self.__listeners.append(func)

    def remove_listener(self, func) -> None:
        """注销监听器。"""
        if func in self.__listeners:
            self.__listeners.remove(func)

    def trigger(self, *args: P.args, **kwargs: P.kwargs) -> None:
        """触发所有监听器，单个监听器异常原样抛出。"""
        for func in list(self.__listeners):
            func(*args, **kwargs)

    def __iadd__(self, func):
        self.add_listener(func)
        return self

    def __isub__(self, func):
        self.remove_listener(func)
        return self


class KaaEvents:
    """一次应用运行期内可观察的任务事件。"""

    def __init__(self) -> None:
        self.task_status_changed: Event[[TaskSpec, str], None] = Event()
        """任务状态变化，状态为 running / finished。"""
        self.stopped: Event[[str, Exception | None], None] = Event()
        """运行结束，参数为 RunOutcome.reason 与原始异常。"""
        self.task_progress: Event[[dict], None] = Event()
        """任务内进度上报。参数为进度 dict，含 ``taskId`` / ``phase`` /
        ``percent`` / ``done`` / ``total`` / ``speed`` / ``speedText`` /
        ``sizeText``。由任务运行线程触发。"""

    def emit_task_progress(
        self,
        task_id: str,
        phase: str,
        *,
        percent: float,
        done: int,
        total: int,
        speed: float = 0.0,
        speed_text: str = '',
        size_text: str = '',
    ) -> None:
        """构造并触发 task_progress 事件的便捷方法。"""
        self.task_progress.trigger({
            'taskId': task_id,
            'phase': phase,
            'percent': percent,
            'done': done,
            'total': total,
            'speed': speed,
            'speedText': speed_text,
            'sizeText': size_text,
        })


_events: KaaEvents | None = None


def get_events() -> KaaEvents:
    """获取应用级事件单例。

    任务代码无法访问 Kaa 实例，通过此单例上报运行期进度。
    """
    global _events
    if _events is None:
        _events = KaaEvents()
    return _events
