"""定时任务配置根模型。纯调度模型与函数已上提至 kotonebot.app.schedule。"""

from __future__ import annotations

from pydantic import BaseModel

from kotonebot.app.schedule import (
    ScheduleEntry,
    ScheduleTrigger,
    compute_next_run,
    due_entries,
    format_trigger_desc,
    should_fire,
)

__all__ = [
    'ScheduleEntry',
    'ScheduleTrigger',
    'SchedulerConfig',
    'compute_next_run',
    'due_entries',
    'format_trigger_desc',
    'should_fire',
]


class SchedulerConfig(BaseModel):
    """定时任务调度配置根模型。"""

    version: int = 1
    """配置版本。"""
    entries: list[ScheduleEntry] = []
    """调度条目。"""
