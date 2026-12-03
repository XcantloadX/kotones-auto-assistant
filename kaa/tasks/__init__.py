"""任务声明与任务目录。任务集合由此处显式注册，装饰器只提供元信息。"""

__all__ = ['TASK_CATALOG', 'TASK_CONFIG_NAMES', 'end_game']

from types import MappingProxyType
from typing import TYPE_CHECKING
from collections.abc import Callable

if TYPE_CHECKING:
    from kaa.config.schema import KaaConfig

from kotonebot.app import TaskCatalog, TaskSpec

from .clear_logs import clear_logs
from .start_game import start_game
from .end_game import end_game

from .daily.acquire_activity_funds import acquire_activity_funds
from .daily.acquire_presents import acquire_presents
from .daily.assignment import assignment
from .daily.capsule_toys import capsule_toys
from .daily.club_reward import club_reward
from .daily.contest import contest
from .daily.mission_reward import mission_reward
from .daily.purchase import purchase
from .daily.upgrade_support_card import upgrade_support_card

from .produce.produce import produce


_TASK_CONFIG_NAMES: dict[str, str] = {
    'acquire_activity_funds': 'activity_funds',
    'acquire_presents': 'presents',
    'assignment': 'assignment',
    'capsule_toys': 'capsule_toys',
    'club_reward': 'club_reward',
    'contest': 'contest',
    'purchase': 'purchase',
    'upgrade_support_card': 'upgrade_support_card',
    'produce': 'produce',
    'mission_reward': 'mission_reward',
}
"""任务 id 到 config.tasks 字段名的映射，供启用判断与 UI 绑定使用。"""

TASK_CONFIG_NAMES = MappingProxyType(_TASK_CONFIG_NAMES)
"""只读的任务配置字段映射。"""

_TASK_FUNCS = (
    clear_logs,
    start_game,
    acquire_activity_funds,
    acquire_presents,
    assignment,
    capsule_toys,
    club_reward,
    contest,
    purchase,
    upgrade_support_card,
    produce,
    mission_reward,
)
"""按注册顺序排列的任务函数元组。"""


def _enabled(task_id: str) -> Callable[['KaaConfig'], bool] | None:
    """生成任务的启用判断。无配置开关的任务始终启用。"""
    config_name = _TASK_CONFIG_NAMES.get(task_id)
    if config_name is None:
        return None
    return lambda config: config.tasks.is_enabled(config_name)


def _build_catalog() -> TaskCatalog:
    """按声明顺序构建任务目录。"""
    catalog = TaskCatalog()
    for func in _TASK_FUNCS:
        task_id = func.task.id
        catalog.register(TaskSpec(
            id=task_id,
            name=func.task.name,
            description=func.task.description,
            func=func,
            enabled=_enabled(task_id),
        ))
    return catalog


TASK_CATALOG = _build_catalog()
"""kaa 任务目录，按 id 索引。"""
