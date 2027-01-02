from collections.abc import Iterable
from types import MappingProxyType

from pydantic import BaseModel

from kaa.config.produce import ProduceData


class SafetyViolationError(PermissionError):
    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category
        self.message = message


GUARDED_TASKS = MappingProxyType({
    'capsule_toys': 'gacha',
    'upgrade_support_card': 'rare_material',
    'purchase': 'shop_spend',
})

SAFE_TASKS = frozenset({
    'clear_logs',
    'start_game',
    'acquire_activity_funds',
    'acquire_presents',
    'assignment',
    'club_reward',
    'contest',
    'mission_reward',
    'produce',
})

HOME_GACHA_TAB_RECT = (560, 1020, 720, 1200)


class SafetyPolicy(BaseModel):
    allow_gacha: bool = False
    allow_jewel_spend: bool = False
    allow_rare_material_spend: bool = False
    allow_shop_purchase: bool = False
    allow_ap_drink: bool = False
    max_produce_runs_per_call: int = 20

    def is_task_allowed(self, task_id: str) -> tuple[bool, str | None]:
        category = GUARDED_TASKS.get(task_id)
        if category is None:
            return True, None
        if category == 'gacha' and not self.allow_gacha:
            return False, f"Task '{task_id}' is blocked by safety policy (gacha disabled)."
        if category == 'rare_material' and not self.allow_rare_material_spend:
            return False, f"Task '{task_id}' is blocked by safety policy (rare material spending disabled)."
        if category == 'shop_spend' and not self.allow_shop_purchase:
            return False, f"Task '{task_id}' is blocked by safety policy (shop purchase disabled)."
        return True, None


def validate_task_ids(
    task_ids: Iterable[str],
    policy: SafetyPolicy,
    *,
    override_safety: bool = False,
) -> list[str]:
    normalized = list(task_ids)
    if override_safety:
        return normalized
    for task_id in normalized:
        allowed, reason = policy.is_task_allowed(task_id)
        if not allowed:
            category = GUARDED_TASKS.get(task_id, 'policy')
            raise SafetyViolationError(category, reason or f"Task '{task_id}' blocked by safety policy.")
    return normalized


def validate_click(
    x: int,
    y: int,
    *,
    at_home: bool,
    policy: SafetyPolicy,
) -> None:
    if not at_home or policy.allow_gacha:
        return
    x1, y1, x2, y2 = HOME_GACHA_TAB_RECT
    if x1 <= x <= x2 and y1 <= y <= y2:
        raise SafetyViolationError(
            'gacha',
            f'Blocked click at ({x}, {y}) on Home Gacha button (rect {HOME_GACHA_TAB_RECT}).',
        )


def validate_produce_data(data: ProduceData, policy: SafetyPolicy) -> None:
    if data.use_ap_drink and not policy.allow_ap_drink:
        raise SafetyViolationError(
            'ap_drink',
            'Produce use_ap_drink=True is blocked by safety policy (allow_ap_drink=False).',
        )
