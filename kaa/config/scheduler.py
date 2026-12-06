"""定时任务配置根模型与读写。纯调度模型与函数已上提至 kotonebot.app.schedule。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kotonebot.app.profile import ProfileLoadError, ProfileStore
from kotonebot.app.schedule import (
    ScheduleEntry,
    ScheduleTrigger,
    compute_next_run,
    due_entries,
    format_trigger_desc,
    should_fire,
)

from .paths import SCHEDULER_FILENAME

if TYPE_CHECKING:
    from .schema import KaaConfig
    from .shared import KaaSharedSettings

__all__ = [
    'ScheduleEntry',
    'ScheduleTrigger',
    'SchedulerConfig',
    'compute_next_run',
    'due_entries',
    'format_trigger_desc',
    'read_scheduler',
    'should_fire',
    'write_scheduler',
]

logger = logging.getLogger(__name__)


class SchedulerConfig(BaseModel):
    """定时任务调度配置根模型。"""

    version: int = 1
    """配置版本。"""
    entries: list[ScheduleEntry] = []
    """调度条目。"""


def read_scheduler(store: ProfileStore[KaaConfig, KaaSharedSettings]) -> SchedulerConfig:
    """读取定时任务配置，文件缺失或损坏时使用默认值。

    定时任务是可选功能，配置损坏不应阻断整个界面启动，因此这里降级为默认值
    并记录错误日志，而不是向上抛异常。

    :param store: 配置 store。
    :returns: 定时任务配置。
    """
    try:
        return store.read_document(SCHEDULER_FILENAME, SchedulerConfig)
    except FileNotFoundError:
        config = SchedulerConfig()
        store.write_document(SCHEDULER_FILENAME, config)
        return config
    except ProfileLoadError:
        logger.error('定时任务配置无法解析，已回退为默认值。', exc_info=True)
        return SchedulerConfig()


def write_scheduler(
    store: ProfileStore[KaaConfig, KaaSharedSettings],
    config: SchedulerConfig,
) -> None:
    """写入定时任务配置。

    :param store: 配置 store。
    :param config: 定时任务配置。
    """
    store.write_document(SCHEDULER_FILENAME, config)
